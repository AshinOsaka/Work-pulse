"""Dialync call sync: copies the configured workspace's calls from Dialync into `dialync_calls`.

Runs in the background jobs under the cluster-wide "dialync-sync" lease (see `BackgroundJobs`). The integration is
configured in the server's environment only (see `app.services.dialync.config`): DIALYNC_API_KEY is sent to
DIALYNC_API_URL, and the calls go to the one workspace named by DIALYNC_COMPANY_ID, never to any other. Each run
matches Dialync agents to that workspace's employees by `employee_code`, then fetches the calls of the last few days
(Dialync filters by India-time date, newest first) page by page and upserts them. Re-reading overlapping
days is harmless: calls are unique per (company_id, dialync_call_id), so a re-sync only refreshes them.

Matching never guesses: an agent whose code is missing, malformed, unknown or shared by several employees (legacy
codes differing only by case) stays unmatched and is listed on the connection for an admin to fix. Its calls are
still stored, and attached to the employee once the agent matches.

An agent matched for the first time (not matched by the last complete sync) also gets its older calls, back to
DIALYNC_INITIAL_BACKFILL_DAYS ago, so a code added late doesn't lose the calls from before the usual window.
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
from app.models.dialync import DialyncConnection
from app.repositories.company import CompanyRepository
from app.repositories.dialync import DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.schemas.common import EMPLOYEE_CODE_MAX_LENGTH, EMPLOYEE_CODE_PATTERN
from app.services.dialync.client import DialyncAPIError, DialyncClient
from app.services.dialync.config import DialyncConfig, dialync_config
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

#: Dialync's call filter takes dates, and its timestamps carry offsets, in India time.
DIALYNC_TZ = ZoneInfo("Asia/Kolkata")
#: Dialync's maximum page size.
PAGE_SIZE = 200
#: Safety stop for one workspace in one run (200,000 calls); if reached, the run doesn't count as complete.
MAX_PAGES = 1000
MAX_UNMATCHED = 200
#: Most agent ids Dialync accepts in one call filter.
MAX_AGENT_IDS = 200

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


def newly_matched(previous: Iterable[Mapping[str, Any]], match: AgentMatch) -> list[str]:
    """Dialync agent ids that match an employee now but did not at the last complete sync (`previous`)."""
    known = {str(agent.get("agent_id")) for agent in previous}
    return [agent_id for agent_id in match.employee_ids if agent_id not in known]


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


class DialyncSync:
    def __init__(
        self,
        *,
        connection_repository: DialyncConnectionRepository,
        call_repository: DialyncCallRepository,
        employee_repository: EmployeeRepository,
        company_repository: CompanyRepository,
        settings: Settings,
        client_factory: ClientFactory = DialyncClient,
    ) -> None:
        self._connections = connection_repository
        self._calls = call_repository
        self._employees = employee_repository
        self._companies = company_repository
        self._settings = settings
        self._client_factory = client_factory
        self._stored_keys_removed = False

    async def sync_all(self) -> bool:
        """Sync the workspace the integration is configured for. Returns whether a sync completed."""
        if not self._stored_keys_removed:
            # Keys stored per workspace by earlier releases are no longer used: don't keep secrets at rest.
            removed = await self._connections.remove_stored_keys()
            if removed:
                logger.info("Removed %d stored Dialync API key(s); the key now comes from DIALYNC_API_KEY", removed)
            self._stored_keys_removed = True

        config = dialync_config(self._settings)
        if config is None:
            return False
        if await self._companies.get_by_id(config.company_id) is None:
            logger.warning("DIALYNC_COMPANY_ID names no workspace on this server; Dialync sync skipped")
            return False

        connection = await self._connections.for_company(config.company_id)
        try:
            return await self.sync_company(connection)
        except Exception:
            logger.exception("Dialync sync failed for company %s", connection.company_id)
            await self._record_error(connection, "internal_error")
            return False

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
        """Sync one workspace's calls. Refuses (False, nothing fetched or stored) any workspace but the configured
        one: the key reads one Dialync account, whose calls belong to that workspace only."""
        company_id = connection.company_id
        config = dialync_config(self._settings)
        if config is None or config.company_id != company_id:
            return False
        started = utcnow()
        client = self._client(config)
        try:
            agents = await client.list_agents()
            match = match_agents(agents, await self._employees.ids_by_code(company_id))
            for agent_id, employee_id in match.employee_ids.items():
                await self._calls.attach_agent(company_id, agent_id, employee_id)

            date_from, date_to = self.window(connection, started)
            # The usual window for every agent, then the days before it for agents matched for the first time.
            fetches: list[tuple[date, date, list[str] | None]] = [(date_from, date_to, None)]
            fresh = newly_matched(connection.matched_agents, match)
            older_from = date_to - timedelta(days=self._settings.dialync_initial_backfill_days)
            if fresh and older_from < date_from:
                logger.info("Fetching older Dialync calls for %d newly matched agent(s)", len(fresh))
                for start in range(0, len(fresh), MAX_AGENT_IDS):
                    fetches.append((older_from, date_from - timedelta(days=1), fresh[start : start + MAX_AGENT_IDS]))

            complete = True
            for fetch_from, fetch_to, agent_ids in fetches:
                done = False
                for page in range(1, MAX_PAGES + 1):
                    result = await client.list_calls(
                        fetch_from.isoformat(),
                        fetch_to.isoformat(),
                        page=page,
                        page_size=PAGE_SIZE,
                        agent_ids=agent_ids,
                    )
                    items = result["items"]
                    documents = [doc for doc in (call_document(item, match) for item in items) if doc is not None]
                    await self._calls.upsert_many(company_id, documents)
                    if not items or page * PAGE_SIZE >= int(result.get("total") or 0):
                        done = True
                        break
                if not done:
                    complete = False
                    break
        except DialyncAPIError as exc:
            await self._record_error(connection, exc.code)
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

    def _client(self, config: DialyncConfig) -> DialyncClient:
        return self._client_factory(
            config.api_url, config.api_key.get_secret_value(), self._settings.dialync_request_timeout_seconds
        )

    async def _record_error(self, connection: DialyncConnection, code: str) -> None:
        await self._connections.set_fields(connection.company_id, connection.id, {"last_error": code})
