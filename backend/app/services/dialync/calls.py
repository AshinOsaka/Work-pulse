"""Reading synced Dialync calls: a page of calls, a per-employee daily summary, and an employee's Dialync state.

Scoped like every other employee read (`AccessScopeService.employee_scope`): admins see the whole workspace, managers
and team leads their people, employees only themselves. Other people's calls also need ACTIVITY_VIEW, as for activity
data; the employee state is profile information and needs only scope. An employee outside the viewer's scope is
reported as not found. Only calls matched to an employee are returned; unmatched calls stay stored until their agent matches.
Days and date ranges are in the workspace timezone, as in the activity reports.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from bson import ObjectId

from app.auth.permissions import Permission
from app.auth.principal import Principal
from app.core.config import Settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.models.company import Company
from app.models.dialync import DialyncCall, DialyncConnection, talk_seconds
from app.models.organization import Employee
from app.repositories.company import CompanyRepository
from app.repositories.dialync import DialyncCallFilter, DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.schemas.common import Page
from app.schemas.dialync import (
    DialyncCallDayOut,
    DialyncCallOut,
    DialyncCallSummaryOut,
    DialyncEmployeeState,
    DialyncEmployeeStateOut,
)
from app.services.access_scope import AccessScopeService
from app.services.dialync.config import configured_for
from app.services.helpers import parse_id

#: Longest summary range, as for the activity reports.
MAX_SUMMARY_DAYS = 92
EMPLOYEE_NOT_FOUND = "Employee not found."


class DialyncCallService:
    def __init__(
        self,
        *,
        calls: DialyncCallRepository,
        connections: DialyncConnectionRepository,
        employees: EmployeeRepository,
        companies: CompanyRepository,
        scopes: AccessScopeService,
        settings: Settings,
    ) -> None:
        self._calls = calls
        self._connections = connections
        self._employees = employees
        self._companies = companies
        self._scopes = scopes
        self._settings = settings

    async def list_calls(
        self,
        principal: Principal,
        *,
        employee_id: str | None,
        date_from: date | None,
        date_to: date | None,
        call_type: str | None,
        outcome: str | None,
        page: int,
        page_size: int,
    ) -> Page[DialyncCallOut]:
        """One page of calls, newest first. `total` counts the same calls the pages are cut from."""
        _check_range(date_from, date_to)
        ids = await self._visible_employee_ids(principal, employee_id)
        start = end = None
        if date_from is not None or date_to is not None:
            start, end = _window(await self._company(principal), date_from, date_to)
        flt = DialyncCallFilter(ids, start=start, end=end, call_type=call_type, outcome=outcome)

        total = await self._calls.count_matching(principal.company_id, flt)
        skip = (page - 1) * page_size
        if skip >= total:  # past the last page: nothing to fetch
            return Page.build(items=[], total=total, page=page, page_size=page_size)
        calls = await self._calls.page(principal.company_id, flt, skip=skip, limit=page_size)
        people = await self._employees.find_by_ids(
            principal.company_id, [c.employee_id for c in calls if c.employee_id is not None]
        )
        return Page.build(
            items=[_call_out(c, people) for c in calls if c.employee_id is not None],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def summary(
        self, principal: Principal, *, employee_id: str | None, date_from: date, date_to: date
    ) -> DialyncCallSummaryOut:
        """Per employee and day: call count, talk time, inbound, outbound and missed calls."""
        _check_range(date_from, date_to)
        if (date_to - date_from).days >= MAX_SUMMARY_DAYS:
            raise BadRequestError(f"Summaries cover at most {MAX_SUMMARY_DAYS} days.", code="range_too_long")
        ids = await self._visible_employee_ids(principal, employee_id)
        company = await self._company(principal)
        start, end = _window(company, date_from, date_to)
        totals = await self._calls.daily_totals(
            principal.company_id, DialyncCallFilter(ids, start=start, end=end), company.timezone
        )
        people = await self._employees.find_by_ids(principal.company_id, [t["_id"]["employee_id"] for t in totals])
        rows = []
        for t in totals:
            employee = people.get(t["_id"]["employee_id"])
            rows.append(
                DialyncCallDayOut(
                    employee_id=str(t["_id"]["employee_id"]),
                    employee_name=employee.full_name if employee else None,
                    day=date.fromisoformat(t["_id"]["day"]),
                    call_count=t["call_count"],
                    talk_seconds=t["talk_seconds"],
                    inbound_count=t["inbound_count"],
                    outbound_count=t["outbound_count"],
                    missed_count=t["missed_count"],
                )
            )
        rows.sort(key=lambda r: (-r.day.toordinal(), (r.employee_name or "").casefold(), r.employee_id))
        return DialyncCallSummaryOut(date_from=date_from, date_to=date_to, timezone=company.timezone, rows=rows)

    async def employee_state(self, principal: Principal, employee_id: str) -> DialyncEmployeeStateOut:
        """no_code, connected or not_connected. The integration being configured for the workspace doesn't make
        anyone connected: the last sync must have matched a Dialync agent to this employee, by the code the
        employee has now. A workspace the server's integration isn't configured for has nobody connected."""
        employee = await self._employee_in_scope(principal, employee_id)
        connection = await self._connection(principal.company_id)
        configured = configured_for(self._settings, principal.company_id)
        code = (employee.employee_code or "").strip().upper()
        if not code:
            state = DialyncEmployeeState.NO_CODE
        elif connection is not None and configured and _matched(connection, employee.id, code):
            state = DialyncEmployeeState.CONNECTED
        else:
            state = DialyncEmployeeState.NOT_CONNECTED
        return DialyncEmployeeStateOut(
            employee_id=str(employee.id),
            state=state,
            last_sync_at=connection.last_sync_at if connection else None,
        )

    # ------------------------------------------------------------------ helpers
    async def _visible_employee_ids(self, principal: Principal, employee_id: str | None) -> list[ObjectId] | None:
        """One employee (404 unless visible), everyone visible, or None for the whole workspace.

        Calls are activity data: as for the activity timeline, anyone may read their own, and other people's need
        ACTIVITY_VIEW on top of scope. A custom role (or a re-ticked built-in) without it keeps its base level's
        scope but sees only its own calls."""
        own_id = principal.user.employee_id
        sees_others = Permission.ACTIVITY_VIEW in principal.permissions
        if employee_id is not None:
            employee = await self._employee_in_scope(principal, employee_id)
            if employee.id != own_id and not sees_others:
                raise NotFoundError(EMPLOYEE_NOT_FOUND, code="employee_not_found")
            return [employee.id]
        if not sees_others:
            return [own_id] if own_id is not None else []
        scope = await self._scopes.employee_scope(principal)
        if scope.filter:
            return await self._employees.ids_matching(principal.company_id, scope.filter)
        return None

    async def _employee_in_scope(self, principal: Principal, employee_id: str) -> Employee:
        oid = parse_id(employee_id, not_found=EMPLOYEE_NOT_FOUND, code="employee_not_found")
        scope = await self._scopes.employee_scope(principal)
        employee = await self._employees.get_in_scope(principal.company_id, oid, scope.filter)
        if employee is None:
            raise NotFoundError(EMPLOYEE_NOT_FOUND, code="employee_not_found")
        return employee

    async def _connection(self, company_id: ObjectId) -> DialyncConnection | None:
        connections = await self._connections.find_many(company_id, limit=1)
        return connections[0] if connections else None

    async def _company(self, principal: Principal) -> Company:
        company = await self._companies.get_by_id(principal.company_id)
        if company is None:
            raise NotFoundError("Workspace not found.")
        return company


def _check_range(date_from: date | None, date_to: date | None) -> None:
    if date_from is not None and date_to is not None and date_to < date_from:
        raise BadRequestError("The end date must not be before the start date.", code="invalid_range")


def _window(company: Company, date_from: date | None, date_to: date | None) -> tuple[datetime | None, datetime | None]:
    """From the start of `date_from` to the end of `date_to` (inclusive days), in the workspace timezone."""
    zone = ZoneInfo(company.timezone)
    start = datetime.combine(date_from, time.min, tzinfo=zone) if date_from is not None else None
    end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=zone) if date_to is not None else None
    return start, end


def _matched(connection: DialyncConnection, employee_id: ObjectId, code: str) -> bool:
    return any(
        agent.get("employee_id") == employee_id and agent.get("employee_code") == code
        for agent in connection.matched_agents
    )


def _call_out(call: DialyncCall, people: dict[ObjectId, Employee]) -> DialyncCallOut:
    employee = people.get(call.employee_id) if call.employee_id is not None else None
    return DialyncCallOut(
        id=str(call.id),
        dialync_call_id=call.dialync_call_id,
        employee_id=str(call.employee_id),
        employee_name=employee.full_name if employee else None,
        agent_name=call.agent_name,
        call_type=call.call_type,
        outcome=call.outcome,
        started_at=call.started_at,
        duration_seconds=call.duration_seconds,
        talk_seconds=talk_seconds(call.call_type, call.duration_seconds),
        has_recording=call.has_recording,
        channel=call.channel,
        contact_name=call.contact_name,
        is_group=call.is_group,
        remote_number_masked=call.remote_number_masked,
    )
