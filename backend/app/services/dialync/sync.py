"""Dialync call sync: copies each connected workspace's calls from Dialync into `dialync_calls`.

Runs in the background jobs under the cluster-wide "dialync-sync" lease (see `BackgroundJobs`). For each enabled
connection: decrypt its API key, match Dialync agents to employees by `employee_code`, then fetch the calls of the
last few days (Dialync filters by India-time date, newest first) page by page and upsert them. Re-reading overlapping
days is harmless: calls are unique per (company_id, dialync_call_id), so a re-sync only refreshes them.

Matching never guesses: an agent whose code is missing, malformed, unknown or shared by several employees (legacy
codes differing only by case) stays unmatched and is listed on the connection for an admin to fix. Its calls are
still stored, and attached to the employee once the agent matches.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from bson import ObjectId

from app.core.config import Settings
from app.core.keys import decrypt_dialync_api_key
from app.models.dialync import DialyncConnection
from app.repositories.dialync import DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.schemas.common import EMPLOYEE_CODE_MAX_LENGTH, EMPLOYEE_CODE_PATTERN
from app.services.dialync.client import DialyncAPIError, DialyncClient
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

#: Dialync's call filter takes dates, and its timestamps carry offsets, in India time.
DIALYNC_TZ = ZoneInfo("Asia/Kolkata")
#: Dialync's maximum page size.
PAGE_SIZE = 200
#: Safety stop for one workspace in one run (200,000 calls); if reached, the run doesn't count as complete.
MAX_PAGES = 1000
MAX_UNMATCHED = 200

_CODE = re.compile(EMPLOYEE_CODE_PATTERN)
_NON_DIGITS = re.compile(r"\D")

ClientFactory = Callable[[str, str, float], DialyncClient]


@dataclass
class AgentMatch:
    #: Dialync agent id -> employee id.
    employee_ids: dict[str, ObjectId] = field(default_factory=dict)
    #: Dialync agent id -> the agent's normalised employee code (matched or not).
    codes: dict[str, str] = field(default_factory=dict)
    unmatched: list[dict[str, Any]] = field(default_factory=list)


def normalize_code(raw: object) -> str | None:
    """Dialync's code in WorkPulse's stored form (trimmed, upper case), or None if it isn't a valid code."""
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper()
    if not code or len(code) > EMPLOYEE_CODE_MAX_LENGTH or not _CODE.match(code):
        return None
    return code


def match_agents(agents: Iterable[Mapping[str, Any]], ids_by_code: Mapping[str, list[ObjectId]]) -> AgentMatch:
    match = AgentMatch()
    for agent in agents:
        agent_id = str(agent.get("id") or "")
        if not agent_id:
            continue
        raw = agent.get("employee_code")
        code = normalize_code(raw)
        if code is not None:
            match.codes[agent_id] = code
        ids = ids_by_code.get(code, []) if code is not None else []

        if len(ids) == 1:
            match.employee_ids[agent_id] = ids[0]
            continue
        if not agent.get("is_active", True):
            continue  # inactive and unmatched: nothing for an admin to act on
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            reason = "no_code"
        elif code is None:
            reason = "invalid_code"
        elif not ids:
            reason = "no_employee"
        else:
            reason = "ambiguous"
        if len(match.unmatched) < MAX_UNMATCHED:
            match.unmatched.append(
                {
                    "agent_id": agent_id,
                    "name": str(agent.get("name") or "")[:200],
                    "employee_code": str(raw)[:64] if raw is not None else None,
                    "reason": reason,
                }
            )
    return match


def _to_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=DIALYNC_TZ)  # Dialync sends offsets; a bare time is India time
    return parsed.astimezone(UTC)


def mask_number(phone: object) -> str | None:
    """Keep only the last four digits of a customer's number (personal data WorkPulse doesn't need in full)."""
    if not isinstance(phone, str):
        return None
    digits = _NON_DIGITS.sub("", phone)
    if len(digits) < 4:
        return None
    return ("+" if phone.strip().startswith("+") else "") + "*" * (len(digits) - 4) + digits[-4:]


def call_document(item: Mapping[str, Any], match: AgentMatch) -> dict[str, Any] | None:
    """One Dialync call (`IntegrationCallOut`) in stored form, or None if it lacks a call or agent id."""
    agent = item.get("agent")
    agent = agent if isinstance(agent, Mapping) else {}
    call_id = str(item.get("id") or "")
    agent_id = str(agent.get("id") or "")
    if not call_id or not agent_id:
        return None
    try:
        duration = max(int(item.get("duration_sec") or 0), 0)
    except (TypeError, ValueError):
        duration = 0
    is_group = item.get("is_group")
    return {
        "dialync_call_id": call_id,
        "dialync_agent_id": agent_id,
        "agent_code": match.codes.get(agent_id),
        "agent_name": agent.get("name"),
        "employee_id": match.employee_ids.get(agent_id),
        "call_type": str(item.get("type") or "unknown"),
        "outcome": str(item.get("outcome") or item.get("type") or "unknown"),
        "started_at": _to_utc(item.get("started_at")),
        "duration_seconds": duration,
        "has_recording": bool(item.get("has_recording")),
        "channel": str(item.get("channel") or "phone"),
        "contact_name": item.get("contact_name"),
        "is_group": is_group if isinstance(is_group, bool) else None,
        "remote_number_masked": mask_number(item.get("phone") or item.get("phone_raw")),
    }


def _error_code(exc: DialyncAPIError) -> str:
    if exc.status_code in (401, 403):
        return "unauthorized"
    if exc.status_code == 429:
        return "rate_limited"
    if exc.status_code is None or exc.status_code >= 500:
        return "unavailable"
    return "rejected"


class DialyncSync:
    def __init__(
        self,
        *,
        connection_repository: DialyncConnectionRepository,
        call_repository: DialyncCallRepository,
        employee_repository: EmployeeRepository,
        settings: Settings,
        client_factory: ClientFactory = DialyncClient,
    ) -> None:
        self._connections = connection_repository
        self._calls = call_repository
        self._employees = employee_repository
        self._settings = settings
        self._client_factory = client_factory

    async def sync_all(self) -> int:
        """Sync every enabled workspace; one failing workspace never stops the others. Returns how many synced."""
        if not self._settings.dialync_api_url:
            return 0
        synced = 0
        for connection in await self._connections.enabled():
            try:
                if await self.sync_company(connection):
                    synced += 1
            except Exception:
                logger.exception("Dialync sync failed for company %s", connection.company_id)
                await self._record_error(connection, "internal_error")
        return synced

    def window(self, connection: DialyncConnection, now: datetime) -> tuple[date, date]:
        """India-time dates to fetch: a backfill on the first sync, else from a few days before the last one."""
        today = now.astimezone(DIALYNC_TZ).date()
        since = connection.calls_synced_until
        if since is None:
            return today - timedelta(days=self._settings.dialync_initial_backfill_days), today
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        start = since.astimezone(DIALYNC_TZ).date() - timedelta(days=self._settings.dialync_sync_lookback_days)
        return min(start, today), today

    async def sync_company(self, connection: DialyncConnection) -> bool:
        company_id = connection.company_id
        started = utcnow()
        try:
            api_key = decrypt_dialync_api_key(self._settings, company_id, connection.api_key_sealed)
        except ValueError:
            await self._record_error(connection, "key_unreadable")  # an admin must enter the key again
            return False

        client = self._client_factory(
            self._settings.dialync_api_url, api_key, self._settings.dialync_request_timeout_seconds
        )
        try:
            agents = await client.list_agents()
            match = match_agents(agents, await self._employees.ids_by_code(company_id))
            for agent_id, employee_id in match.employee_ids.items():
                await self._calls.attach_agent(company_id, agent_id, employee_id)

            date_from, date_to = self.window(connection, started)
            complete = False
            for page in range(1, MAX_PAGES + 1):
                result = await client.list_calls(
                    date_from.isoformat(), date_to.isoformat(), page=page, page_size=PAGE_SIZE
                )
                items = result["items"]
                documents = [doc for doc in (call_document(item, match) for item in items) if doc is not None]
                await self._calls.upsert_many(company_id, documents)
                if not items or page * PAGE_SIZE >= int(result.get("total") or 0):
                    complete = True
                    break
        except DialyncAPIError as exc:
            await self._record_error(connection, _error_code(exc))
            return False

        if not complete:
            logger.warning("Dialync sync for company %s stopped after %d pages", company_id, MAX_PAGES)
            await self._record_error(connection, "incomplete")
            return False

        await self._connections.set_fields(
            company_id,
            connection.id,
            {
                "calls_synced_until": started,
                "last_sync_at": utcnow(),
                "last_error": None,
                "unmatched_agents": match.unmatched,
                "matched_agents": [
                    {"agent_id": agent_id, "employee_id": employee_id, "employee_code": match.codes.get(agent_id)}
                    for agent_id, employee_id in match.employee_ids.items()
                ],
            },
        )
        return True

    async def _record_error(self, connection: DialyncConnection, code: str) -> None:
        await self._connections.set_fields(connection.company_id, connection.id, {"last_error": code})
