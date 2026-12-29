"""Employee use-cases: directory, profiles, reporting lines, status and invitations."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from bson import ObjectId
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.auth.effective import permissions_for_user
from app.auth.permissions import Permission, Role, can_assign_role
from app.auth.principal import Principal
from app.auth.sections import valid_sections
from app.core.config import Settings
from app.core.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.core.object_storage import ObjectNotFoundError, ObjectStorage
from app.core.security import UNUSABLE_PASSWORD, generate_opaque_token, hash_token
from app.models.auth_tokens import InvitationToken
from app.models.organization import Department, Employee, EmployeeStatus, Team
from app.models.user import User, UserStatus
from app.repositories.auth_tokens import InvitationTokenRepository, RefreshTokenRepository
from app.repositories.company import CompanyRepository
from app.repositories.organization import (
    DepartmentRepository,
    DeviceRepository,
    EmployeeQuery,
    EmployeeRepository,
    TeamRepository,
)
from app.repositories.role import RoleRepository
from app.repositories.user import UserRepository
from app.schemas.common import Page
from app.schemas.organization import (
    AccessState,
    AccountOut,
    CountByRef,
    EmployeeCreate,
    EmployeeDetailOut,
    EmployeeListParams,
    EmployeeOut,
    EmployeeRef,
    EmployeeUpdate,
    PeopleSummary,
    Ref,
)
from app.services.access_scope import AccessScopeService, EmployeeScope
from app.services.audit_service import AuditService
from app.services.context import RequestMeta
from app.services.dialync.config import configured_for
from app.services.email_service import EmailDeliveryError, EmailService
from app.services.helpers import (
    date_to_datetime,
    datetime_to_date,
    duplicate_key_fields,
    parse_id,
    parse_ref,
)
from app.utils.text import normalise_email
from app.utils.time import utcnow

_ACCESS_BY_USER_STATUS: dict[UserStatus, AccessState] = {
    UserStatus.ACTIVE: "active",
    UserStatus.INVITED: "invited",
    UserStatus.SUSPENDED: "suspended",
    UserStatus.DEACTIVATED: "deactivated",
}
_REQUIRED_FIELDS = ("full_name", "email", "employment_type", "timezone")


def _code_taken_error() -> ConflictError:
    return ConflictError(
        "Another employee already uses this employee ID.",
        code="employee_code_taken",
        details={"field": "employee_code"},
    )


def employee_ref(employee: Employee) -> EmployeeRef:
    return EmployeeRef(
        id=str(employee.id),
        full_name=employee.full_name,
        email=employee.email,
        job_title=employee.job_title,
        status=employee.status,
    )


@dataclass(frozen=True, slots=True)
class _Relations:
    department_id: ObjectId | None
    team_id: ObjectId | None
    manager_employee_id: ObjectId | None


class EmployeeService:
    def __init__(
        self,
        *,
        settings: Settings,
        employees: EmployeeRepository,
        departments: DepartmentRepository,
        teams: TeamRepository,
        users: UserRepository,
        roles: RoleRepository,
        companies: CompanyRepository,
        devices: DeviceRepository,
        invitations: InvitationTokenRepository,
        refresh_tokens: RefreshTokenRepository,
        scopes: AccessScopeService,
        email: EmailService,
        audit: AuditService,
        db: AsyncDatabase[Any],
        storage: ObjectStorage,
    ) -> None:
        self._settings = settings
        self._employees = employees
        self._departments = departments
        self._teams = teams
        self._users = users
        self._roles = roles
        self._companies = companies
        self._devices = devices
        self._invitations = invitations
        self._refresh_tokens = refresh_tokens
        self._scopes = scopes
        self._email = email
        self._audit = audit
        self._db = db
        self._storage = storage

    # ------------------------------------------------------------------ queries
    async def list_employees(self, principal: Principal, params: EmployeeListParams) -> Page[EmployeeOut]:
        scope = await self._scopes.employee_scope(principal)
        query = EmployeeQuery(
            search=params.search or None,
            statuses=params.status,
            department_id=parse_ref(params.department_id, "department_id"),
            team_id=parse_ref(params.team_id, "team_id"),
            manager_id=parse_ref(params.manager_id, "manager_id"),
            sort=params.sort,
            descending=params.order == "desc",
            skip=(params.page - 1) * params.page_size,
            limit=params.page_size,
            extra=scope.filter or {},
        )
        items, total = await self._employees.search(principal.company_id, query)
        return Page[EmployeeOut].build(
            await self._present_many(principal.company_id, items), total, params.page, params.page_size
        )

    async def get(self, principal: Principal, employee_id: str) -> EmployeeDetailOut:
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        return await self._present_detail(employee, scope)

    async def options(self, principal: Principal, search: str | None) -> list[EmployeeRef]:
        """Lightweight list for pickers (manager, team lead, department head)."""
        scope = await self._scopes.employee_scope(principal)
        items, _ = await self._employees.search(
            principal.company_id,
            EmployeeQuery(
                search=search or None,
                statuses=(EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE),
                limit=200,
                extra=scope.filter or {},
            ),
        )
        return [employee_ref(e) for e in items]

    async def managers(self, principal: Principal) -> list[EmployeeRef]:
        """Employees who manage at least one employee visible to the caller."""
        scope = await self._scopes.employee_scope(principal)
        ids = await self._employees.distinct_manager_ids(principal.company_id, scope.filter)
        found = await self._employees.find_by_ids(principal.company_id, ids)
        return sorted((employee_ref(e) for e in found.values()), key=lambda r: r.full_name.lower())

    async def summary(self, principal: Principal) -> PeopleSummary:
        company_id = principal.company_id
        scope = await self._scopes.employee_scope(principal)
        by_status = await self._employees.status_counts(company_id, scope.filter)
        by_department = await self._employees.counts_by(company_id, "department_id", scope.filter)
        departments = await self._departments.find_by_ids(company_id, [k for k in by_department if k])
        user_ids = await self._employees.distinct_user_ids(company_id, scope.filter)
        pending = (
            await self._users.count(
                company_id, {"_id": {"$in": user_ids}, "status": UserStatus.INVITED.value}
            )
            if user_ids
            else 0
        )
        breakdown = [
            CountByRef(
                id=str(key) if key else None,
                name=departments[key].name if key in departments else "Unassigned",
                count=count,
            )
            for key, count in by_department.items()
            if key is None or key in departments
        ]
        breakdown.sort(key=lambda row: (-row.count, row.name.lower()))
        recent = await self._employees.recent(company_id, scope.filter)
        return PeopleSummary(
            total=sum(by_status.values()),
            by_status={s.value: by_status.get(s.value, 0) for s in EmployeeStatus},
            pending_invitations=pending,
            departments=breakdown,
            recent=[employee_ref(e) for e in recent],
        )

    # ------------------------------------------------------------------ commands
    async def create(
        self, principal: Principal, data: EmployeeCreate, meta: RequestMeta
    ) -> EmployeeDetailOut:
        company_id = principal.company_id
        invite_level = Role.EMPLOYEE
        invite_key = Role.EMPLOYEE.value
        if data.invite:
            role_doc = await self._roles.get_effective(company_id, data.role)
            if role_doc is None:
                raise BadRequestError("Unknown role.", code="invalid_role", details={"field": "role"})
            invite_level = Role(role_doc.base_level)
            invite_key = role_doc.key
            self._ensure_can_invite(principal, invite_level)
        email = normalise_email(data.email)
        if data.invite and await self._users.email_exists(email):
            raise ConflictError(
                "A user account with this email already exists.",
                code="email_taken",
                details={"field": "email"},
            )
        await self._ensure_code_available(company_id, data.employee_code)

        relations = await self._validate_relations(
            company_id,
            employee_id=None,
            department_id=parse_ref(data.department_id, "department_id"),
            team_id=parse_ref(data.team_id, "team_id"),
            manager_id=parse_ref(data.manager_employee_id, "manager_employee_id"),
        )
        employee = Employee(
            company_id=company_id,
            full_name=data.full_name,
            email=email,
            employee_code=data.employee_code,
            job_title=data.job_title or None,
            department_id=relations.department_id,
            team_id=relations.team_id,
            manager_employee_id=relations.manager_employee_id,
            employment_type=data.employment_type,
            timezone=data.timezone or await self._company_timezone(company_id),
            location=data.location or None,
            hired_on=date_to_datetime(data.hired_on),
        )
        try:
            await self._employees.create(company_id, employee)
        except DuplicateKeyError as exc:
            raise self._duplicate_error(exc) from exc

        invitation_error: EmailDeliveryError | None = None
        if data.invite:
            try:
                employee = await self._create_invited_user(principal, employee, invite_level, invite_key)
            except EmailDeliveryError as exc:
                invitation_error = exc  # employee and account exist; reported after the audit record below
            except Exception:
                await self._employees.delete_by_id(company_id, employee.id)
                raise

        await self._audit.record(
            "employee.created",
            company_id=company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(employee.id),
            subject_employee_id=employee.id,
            meta=meta,
            metadata={"invited": data.invite},
        )
        if invitation_error is not None:
            raise invitation_error
        return await self._present_detail(employee, EmployeeScope(company_id, unrestricted=True))

    async def update(
        self, principal: Principal, employee_id: str, data: EmployeeUpdate, meta: RequestMeta
    ) -> EmployeeDetailOut:
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        changes: dict[str, Any] = data.model_dump(exclude_unset=True)

        for field in _REQUIRED_FIELDS:
            if field in changes and changes[field] is None:
                raise BadRequestError(
                    f"{field} cannot be empty.", code="invalid_field", details={"field": field}
                )

        if "email" in changes:
            new_email = normalise_email(changes["email"])
            changes["email"] = new_email
            # Changing the login email of an account is allowed (and audited); just make
            # sure the new address isn't already taken by another account first.
            if (
                new_email != employee.email
                and employee.user_id
                and await self._users.email_exists(new_email)
            ):
                raise ConflictError(
                    "Another account already uses this email address.",
                    code="email_taken",
                    details={"field": "email"},
                )

        if "employee_code" in changes and not await self._is_code_change(
            principal.company_id, employee, changes["employee_code"]
        ):
            del changes["employee_code"]

        relation_keys = {"department_id", "team_id", "manager_employee_id"}
        if relation_keys & changes.keys():
            relations = await self._validate_relations(
                principal.company_id,
                employee_id=employee.id,
                department_id=parse_ref(changes["department_id"], "department_id")
                if "department_id" in changes
                else employee.department_id,
                team_id=parse_ref(changes["team_id"], "team_id")
                if "team_id" in changes
                else employee.team_id,
                manager_id=parse_ref(changes["manager_employee_id"], "manager_employee_id")
                if "manager_employee_id" in changes
                else employee.manager_employee_id,
            )
            changes.update(
                department_id=relations.department_id,
                team_id=relations.team_id,
                manager_employee_id=relations.manager_employee_id,
            )

        if "hired_on" in changes:
            changes["hired_on"] = date_to_datetime(changes["hired_on"])
        for optional in ("job_title", "location"):
            if optional in changes and not changes[optional]:
                changes[optional] = None

        if not changes:
            return await self._present_detail(employee, scope)

        try:
            updated = await self._employees.update_by_id(principal.company_id, employee.id, changes)
        except DuplicateKeyError as exc:
            raise self._duplicate_error(exc) from exc
        if updated is None:
            raise NotFoundError("Employee not found.", code="employee_not_found")

        if updated.user_id:
            account_updates: dict[str, Any] = {}
            if "full_name" in changes:
                account_updates["full_name"] = updated.full_name
            if "email" in changes and updated.email != employee.email:
                # Keep the sign-in email in step with the profile email.
                account_updates["email"] = updated.email
            if account_updates:
                await self._users.update_by_id(
                    principal.company_id, updated.user_id, account_updates
                )

        await self._audit.record(
            "employee.updated",
            company_id=principal.company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(employee.id),
            subject_employee_id=employee.id,
            meta=meta,
            metadata={"fields": sorted(changes)},
        )
        return await self._present_detail(updated, scope)

    async def change_status(
        self, principal: Principal, employee_id: str, status: EmployeeStatus, meta: RequestMeta
    ) -> EmployeeDetailOut:
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        if employee.id == principal.user.employee_id:
            raise BadRequestError(
                "You cannot change your own employment status.", code="cannot_change_own_status"
            )
        if employee.status == status:
            return await self._present_detail(employee, scope)

        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id) if employee.user_id else None
        )
        changes: dict[str, Any] = {"status": status}

        if status == EmployeeStatus.TERMINATED:
            if user and user.role == Role.COMPANY_ADMIN and user.status == UserStatus.ACTIVE:
                await self._ensure_not_last_admin(principal.company_id)
            changes["terminated_at"] = utcnow()
            if user:
                await self._users.update_by_id(
                    principal.company_id, user.id, {"status": UserStatus.DEACTIVATED}
                )
                await self._refresh_tokens.revoke_all_for_user(
                    principal.company_id, user.id, "employee_terminated"
                )
                await self._invitations.invalidate_for_user(principal.company_id, user.id)
        else:
            changes["terminated_at"] = None
            if user and employee.status == EmployeeStatus.TERMINATED:
                # Restore access: users who never set a password go back to "invited".
                restored = UserStatus.ACTIVE if user.password_changed_at else UserStatus.INVITED
                await self._users.update_by_id(principal.company_id, user.id, {"status": restored})

        updated = await self._employees.update_by_id(principal.company_id, employee.id, changes)
        if updated is None:
            raise NotFoundError("Employee not found.", code="employee_not_found")
        await self._audit.record(
            "employee.status_changed",
            company_id=principal.company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(employee.id),
            subject_employee_id=employee.id,
            meta=meta,
            metadata={"from": employee.status.value, "to": status.value},
        )
        return await self._present_detail(updated, scope)

    async def delete(self, principal: Principal, employee_id: str, meta: RequestMeta) -> None:
        """Permanently remove an employee and ALL of their data. Irreversible (admins only).

        Terminating keeps the record and history; this erases it: the employee, their account, devices,
        work sessions, activity and daily summaries, screenshots and download ZIPs (files included), live-view
        history, time claims, USB/phone/automation-check logs, report snapshots, notifications and task
        assignments. The audit trail is kept — it is the record of what was done, including this.
        """
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        if employee.id == principal.user.employee_id:
            raise BadRequestError("You cannot delete your own record.", code="cannot_delete_self")
        if employee.status != EmployeeStatus.TERMINATED:
            # A safety step: nobody is erased by one wrong click. Terminating keeps their history; deleting is a
            # second, deliberate step after that.
            raise BadRequestError(
                "Terminate this employee first. Only terminated employees can be deleted permanently.",
                code="terminate_first",
            )
        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id) if employee.user_id else None
        )
        if user and user.role == Role.COMPANY_ADMIN:
            await self._ensure_not_last_admin(principal.company_id)

        company_id = principal.company_id
        emp_id = employee.id

        await self._purge_screenshot_objects(company_id, emp_id)
        by_employee = {"company_id": company_id, "employee_id": emp_id}
        # Live-view history hangs off the sessions, so it goes before them.
        sessions = [doc["_id"] async for doc in self._db["live_sessions"].find(by_employee, {"_id": 1})]
        if sessions:
            await self._db["live_session_events"].delete_many(
                {"company_id": company_id, "session_id": {"$in": sessions}}
            )
        # Report e-mails that covered several people just stop naming this one.
        await self._db["auto_report_deliveries"].update_many(
            {"company_id": company_id, "employee_ids": emp_id}, {"$pull": {"employee_ids": emp_id}}
        )
        for name in (
            "time_claims",
            "daily_summaries",
            "device_connections",
            "usb_file_reports",
            "automation_checks",
            "auto_report_snapshots",
            "auto_report_alert_log",
            "screenshot_requests",
        ):
            await self._db[name].delete_many(by_employee)
        for name in (
            "activity_segments",
            "activity_daily",
            "website_daily",
            "window_title_daily",
            "work_sessions",
            "agent_events",
            "screenshots",
            "live_sessions",
            "time_entries",
            "productivity_daily",
            "devices",
            "notifications",
            "dialync_calls",
        ):
            await self._db[name].delete_many(by_employee)
        await self._db["tasks"].update_many(
            {"company_id": company_id, "assignee_ids": emp_id}, {"$pull": {"assignee_ids": emp_id}}
        )

        if user:
            if user.status == UserStatus.ACTIVE:
                await self._refresh_tokens.revoke_all_for_user(company_id, user.id, "employee_deleted")
            for name in (
                "refresh_tokens",
                "password_reset_tokens",
                "email_verification_tokens",
                "invitation_tokens",
                "assistant_conversations",
                "auth_sessions",
            ):
                await self._db[name].delete_many({"company_id": company_id, "user_id": user.id})
            await self._db["notifications"].delete_many(
                {"company_id": company_id, "recipient_user_id": user.id}
            )
            await self._db["users"].delete_one({"company_id": company_id, "_id": user.id})

        await self._db["employees"].delete_one({"company_id": company_id, "_id": emp_id})
        await self._audit.record(
            "employee.deleted",
            company_id=company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(emp_id),
            meta=meta,
            metadata={"name": employee.full_name, "email": employee.email},
        )

    async def _purge_screenshot_objects(self, company_id: ObjectId, employee_id: ObjectId) -> None:
        """Delete the stored files for an employee's screenshots (images and thumbnails) and screenshot download
        ZIPs before their documents go."""
        by_employee = {"company_id": company_id, "employee_id": employee_id}
        cursor = self._db["screenshots"].find(by_employee, {"object_key": 1, "thumb_key": 1})
        keys = [doc[k] async for doc in cursor for k in ("object_key", "thumb_key") if doc.get(k)]
        zips = self._db["screenshot_requests"].find(by_employee, {"object_key": 1})
        keys += [doc["object_key"] async for doc in zips if doc.get("object_key")]
        if keys:
            with contextlib.suppress(ObjectNotFoundError):
                await self._storage.delete(*keys)

    async def invite(
        self, principal: Principal, employee_id: str, role_key: str, meta: RequestMeta
    ) -> EmployeeDetailOut:
        """Create an account and send an invitation, or re-send a pending one. `role_key` is built-in or custom."""
        role_doc = await self._roles.get_effective(principal.company_id, role_key)
        if role_doc is None:
            raise BadRequestError("Unknown role.", code="invalid_role", details={"field": "role"})
        level = Role(role_doc.base_level)
        self._ensure_can_invite(principal, level)
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        if employee.status == EmployeeStatus.TERMINATED:
            raise BadRequestError("Terminated employees cannot be invited.", code="employee_terminated")

        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id) if employee.user_id else None
        )
        if user is None:
            if await self._users.email_exists(employee.email):
                raise ConflictError("A user account with this email already exists.", code="email_taken")
            employee = await self._create_invited_user(principal, employee, level, role_doc.key)
        elif user.status == UserStatus.INVITED:
            if (user.role_key or user.role.value) != role_doc.key:
                user = (
                    await self._users.update_by_id(
                        principal.company_id, user.id, {"role": level.value, "role_key": role_doc.key}
                    )
                    or user
                )
            await self._send_invitation(principal, user)
        else:
            raise ConflictError("This employee already has an active account.", code="account_exists")

        await self._audit.record(
            "employee.invited",
            company_id=principal.company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(employee.id),
            subject_employee_id=employee.id,
            meta=meta,
            metadata={"role": role_doc.key},
        )
        return await self._present_detail(employee, scope)

    async def cancel_invitation(
        self, principal: Principal, employee_id: str, meta: RequestMeta
    ) -> EmployeeDetailOut:
        """Withdraw a pending invitation: the link stops working and the not-yet-used account is removed, so the
        employee is back to "no website account". Their laptop, activity and history are untouched (a laptop set
        up with a code doesn't use the account). Only an invitation that was never accepted can be cancelled."""
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id) if employee.user_id else None
        )
        if user is None or user.status != UserStatus.INVITED:
            raise ConflictError(
                "There is no pending invitation to cancel. Someone who already set a password keeps their "
                "account; terminate them to remove access.",
                code="no_pending_invitation",
            )
        company_id = principal.company_id
        await self._invitations.invalidate_for_user(company_id, user.id)
        for name in (
            "invitation_tokens",
            "password_reset_tokens",
            "email_verification_tokens",
            "refresh_tokens",
        ):
            await self._db[name].delete_many({"company_id": company_id, "user_id": user.id})
        await self._db["users"].delete_one({"company_id": company_id, "_id": user.id})
        updated = await self._employees.update_by_id(company_id, employee.id, {"user_id": None})
        await self._audit.record(
            "employee.invitation_cancelled",
            company_id=company_id,
            actor_user_id=principal.user_id,
            target_type="employee",
            target_id=str(employee.id),
            subject_employee_id=employee.id,
            meta=meta,
            metadata={"to": employee.email},
        )
        return await self._present_detail(updated or employee, scope)

    async def account_for_password_reset(self, principal: Principal, employee_id: str) -> User:
        """Resolve an employee's active account so an admin can trigger a password reset.

        The admin never sees or sets the password: the caller emails the person a
        reset link they complete themselves. Managing accounts needs USER_MANAGE.
        """
        if Permission.USER_MANAGE not in principal.permissions:
            raise ForbiddenError(
                "You do not have permission to manage accounts.",
                code="insufficient_permissions",
                details={"missing": [Permission.USER_MANAGE.value]},
            )
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id)
            if employee.user_id
            else None
        )
        if user is None or user.status == UserStatus.INVITED:
            raise ConflictError(
                "This employee hasn't set up an account yet. Use “Resend invitation” instead.",
                code="no_active_account",
            )
        if user.status != UserStatus.ACTIVE:
            raise ConflictError(
                "This account isn't active, so its password can't be reset.",
                code="account_inactive",
            )
        return user

    async def set_hidden_sections(
        self, principal: Principal, employee_id: str, sections: list[str], meta: RequestMeta
    ) -> EmployeeDetailOut:
        """Hide (or reveal) dashboard sections for one person. Managing accounts needs USER_MANAGE.

        This is a visibility control over the person's own navigation, routes and profile; it does not
        change their role, permissions or scope, so it never grants or widens access to anyone's data.
        """
        if Permission.USER_MANAGE not in principal.permissions:
            raise ForbiddenError(
                "You do not have permission to manage accounts.",
                code="insufficient_permissions",
                details={"missing": [Permission.USER_MANAGE.value]},
            )
        scope = await self._scopes.employee_scope(principal)
        employee = await self._get_visible(principal, employee_id, scope)
        user = (
            await self._users.get_by_id(principal.company_id, employee.user_id)
            if employee.user_id
            else None
        )
        if user is None:
            raise ConflictError(
                "This employee doesn't have an account yet, so there's no dashboard to configure.",
                code="no_active_account",
            )
        cleaned = valid_sections(sections)
        if cleaned != list(user.hidden_sections):
            await self._users.update_by_id(
                principal.company_id, user.id, {"hidden_sections": cleaned}
            )
            await self._audit.record(
                "employee.sections_updated",
                company_id=principal.company_id,
                actor_user_id=principal.user_id,
                target_type="employee",
                target_id=str(employee.id),
                subject_employee_id=employee.id,
                meta=meta,
                metadata={"hidden_sections": cleaned},
            )
        return await self._present_detail(employee, scope)

    # ------------------------------------------------------------------ internals
    async def _company_timezone(self, company_id: ObjectId) -> str:
        company = await self._companies.get_by_id(company_id)
        return company.timezone if company else "UTC"

    async def _get_visible(self, principal: Principal, employee_id: str, scope: EmployeeScope) -> Employee:
        oid = parse_id(employee_id, not_found="Employee not found.", code="employee_not_found")
        employee = await self._employees.get_in_scope(principal.company_id, oid, scope.filter)
        if employee is None:
            # Same response for "other tenant", "out of scope" and "does not exist".
            raise NotFoundError("Employee not found.", code="employee_not_found")
        return employee

    @staticmethod
    def _ensure_can_invite(principal: Principal, role: Role) -> None:
        if Permission.USER_MANAGE not in principal.permissions:
            raise ForbiddenError(
                "You do not have permission to invite users.",
                code="insufficient_permissions",
                details={"missing": [Permission.USER_MANAGE.value]},
            )
        if not can_assign_role(principal.role, role):
            raise ForbiddenError(
                "You cannot grant this role.", code="role_not_assignable", details={"field": "role"}
            )

    async def _ensure_not_last_admin(self, company_id: ObjectId) -> None:
        if await self._users.count_active_with_role(company_id, Role.COMPANY_ADMIN.value) <= 1:
            raise ConflictError("A workspace must keep at least one active Company Admin.", code="last_admin")

    async def _validate_relations(
        self,
        company_id: ObjectId,
        *,
        employee_id: ObjectId | None,
        department_id: ObjectId | None,
        team_id: ObjectId | None,
        manager_id: ObjectId | None,
    ) -> _Relations:
        if department_id and not await self._departments.get_by_id(company_id, department_id):
            raise BadRequestError(
                "Department not found.", code="invalid_department", details={"field": "department_id"}
            )

        if team_id:
            team = await self._teams.get_by_id(company_id, team_id)
            if team is None:
                raise BadRequestError("Team not found.", code="invalid_team", details={"field": "team_id"})
            if team.department_id:
                if department_id is None:
                    department_id = team.department_id
                elif department_id != team.department_id:
                    raise BadRequestError(
                        "The selected team belongs to a different department.",
                        code="team_department_mismatch",
                        details={"field": "team_id"},
                    )

        if manager_id:
            if manager_id == employee_id:
                raise BadRequestError(
                    "An employee cannot manage themselves.",
                    code="invalid_manager",
                    details={"field": "manager_employee_id"},
                )
            manager = await self._employees.get_by_id(company_id, manager_id)
            if manager is None or manager.status == EmployeeStatus.TERMINATED:
                raise BadRequestError(
                    "Manager not found.", code="invalid_manager", details={"field": "manager_employee_id"}
                )
            if employee_id and manager_id in await self._employees.descendant_ids(company_id, employee_id):
                raise BadRequestError(
                    "This would create a circular reporting line.",
                    code="manager_cycle",
                    details={"field": "manager_employee_id"},
                )

        return _Relations(department_id, team_id, manager_id)

    async def _ensure_code_available(
        self, company_id: ObjectId, code: str, *, exclude_id: ObjectId | None = None
    ) -> None:
        """Codes are unique within a company whatever their case. New codes are all upper-case, so the unique
        index still catches two requests racing for the same code."""
        if await self._employees.code_in_use(company_id, code, exclude_id=exclude_id):
            raise _code_taken_error()

    async def _is_code_change(self, company_id: ObjectId, employee: Employee, code: str | None) -> bool:
        """Check a requested employee-code update; False when it changes nothing and is dropped."""
        if code is None:
            if employee.employee_code:
                raise BadRequestError(
                    "An assigned employee ID can be changed but not removed.",
                    code="employee_code_required",
                    details={"field": "employee_code"},
                )
            return False  # an older employee without a code: nothing to clear
        if employee.employee_code and employee.employee_code.upper() == code:
            # Their own code, re-sent (e.g. a whole form saved): kept exactly as stored, even if it predates
            # upper-casing.
            return False
        if employee.employee_code and await self._is_linked_to_dialync(company_id, employee):
            raise ConflictError(
                "This employee is linked to Dialync. Their code can't be changed.",
                code="employee_code_linked_to_dialync",
                details={"field": "employee_code"},
            )
        await self._ensure_code_available(company_id, code, exclude_id=employee.id)
        return True

    async def _is_linked_to_dialync(self, company_id: ObjectId, employee: Employee) -> bool:
        """The same test as the "connected" state on the employee's profile: Dialync is set up for this workspace and
        its last sync matched an agent to this employee by the code they have now."""
        if not configured_for(self._settings, company_id):
            return False
        current = (employee.employee_code or "").strip().upper()
        found = await self._db["dialync_connections"].find_one(
            {
                "company_id": company_id,
                "matched_agents": {"$elemMatch": {"employee_id": employee.id, "employee_code": current}},
            },
            projection={"_id": 1},
        )
        return found is not None

    @staticmethod
    def _duplicate_error(exc: DuplicateKeyError) -> ConflictError:
        fields = duplicate_key_fields(exc)
        if "employee_code" in fields:
            return _code_taken_error()
        return ConflictError(
            "An employee with this email already exists.",
            code="employee_email_taken",
            details={"field": "email"},
        )

    async def _create_invited_user(
        self, principal: Principal, employee: Employee, role: Role, role_key: str
    ) -> Employee:
        user = User(
            company_id=employee.company_id,
            email=employee.email,
            full_name=employee.full_name,
            password_hash=UNUSABLE_PASSWORD,
            role=role,
            role_key=role_key,
            status=UserStatus.INVITED,
            employee_id=employee.id,
        )
        try:
            await self._users.create(employee.company_id, user)
        except DuplicateKeyError as exc:
            raise ConflictError(
                "A user account with this email already exists.",
                code="email_taken",
                details={"field": "email"},
            ) from exc
        try:
            updated = await self._employees.update_by_id(
                employee.company_id, employee.id, {"user_id": user.id}
            )
            await self._send_invitation(principal, user)
        except EmailDeliveryError as exc:
            # The account is complete; only the e-mail is missing, and "Resend invitation" sends a fresh one.
            raise EmailDeliveryError(
                "The account was created, but the invitation e-mail couldn't be sent. "
                "Use “Resend invitation” on their profile to try again."
            ) from exc
        except Exception:
            # Don't leave an account behind that blocks a retry with "email already taken".
            await self._users.delete_by_id(employee.company_id, user.id)
            await self._employees.update_by_id(employee.company_id, employee.id, {"user_id": None})
            raise
        return updated or employee

    async def _send_invitation(self, principal: Principal, user: User) -> None:
        await self._invitations.invalidate_for_user(user.company_id, user.id)
        raw = generate_opaque_token()
        await self._invitations.create(
            user.company_id,
            InvitationToken(
                company_id=user.company_id,
                user_id=user.id,
                email=user.email,
                token_hash=hash_token(raw),
                invited_by_user_id=principal.user_id,
                expires_at=utcnow() + timedelta(days=self._settings.invitation_token_expire_days),
            ),
        )
        company = await self._companies.get_by_id(user.company_id)
        await self._email.send_invitation(
            to=user.email,
            name=user.full_name,
            company_name=company.name if company else "your company",
            inviter_name=principal.user.full_name,
            token=raw,
        )

    async def _present_many(self, company_id: ObjectId, employees: list[Employee]) -> list[EmployeeOut]:
        departments = await self._departments.find_by_ids(
            company_id, [e.department_id for e in employees if e.department_id]
        )
        teams = await self._teams.find_by_ids(company_id, [e.team_id for e in employees if e.team_id])
        managers = await self._employees.find_by_ids(
            company_id, [e.manager_employee_id for e in employees if e.manager_employee_id]
        )
        users = await self._users.find_by_ids(company_id, [e.user_id for e in employees if e.user_id])
        return [self._to_out(e, departments, teams, managers, users) for e in employees]

    @staticmethod
    def _to_out(
        employee: Employee,
        departments: dict[ObjectId, Department],
        teams: dict[ObjectId, Team],
        managers: dict[ObjectId, Employee],
        users: dict[ObjectId, User],
    ) -> EmployeeOut:
        department = departments.get(employee.department_id) if employee.department_id else None
        team = teams.get(employee.team_id) if employee.team_id else None
        manager = managers.get(employee.manager_employee_id) if employee.manager_employee_id else None
        user = users.get(employee.user_id) if employee.user_id else None
        return EmployeeOut(
            id=str(employee.id),
            full_name=employee.full_name,
            email=employee.email,
            employee_code=employee.employee_code,
            job_title=employee.job_title,
            employment_type=employee.employment_type,
            status=employee.status,
            timezone=employee.timezone,
            location=employee.location,
            hired_on=datetime_to_date(employee.hired_on),
            terminated_at=employee.terminated_at,
            department=Ref(id=str(department.id), name=department.name) if department else None,
            team=Ref(id=str(team.id), name=team.name) if team else None,
            manager=employee_ref(manager) if manager else None,
            account=AccountOut(
                user_id=str(user.id),
                role=user.role,
                role_key=user.role_key or user.role.value,
                status=user.status,
                email_verified=user.email_verified,
                last_login_at=user.last_login_at,
            )
            if user
            else None,
            access=_ACCESS_BY_USER_STATUS[user.status] if user else "none",
            created_at=employee.created_at,
            updated_at=employee.updated_at,
        )

    async def _present_detail(self, employee: Employee, scope: EmployeeScope) -> EmployeeDetailOut:
        company_id = employee.company_id
        [base] = await self._present_many(company_id, [employee])
        reports, _ = await self._employees.search(
            company_id, EmployeeQuery(manager_id=employee.id, limit=200, extra=scope.filter or {})
        )
        device_count = await self._devices.count(
            company_id, {"employee_id": employee.id, "status": {"$ne": "revoked"}}
        )
        user = await self._users.get_by_id(company_id, employee.user_id) if employee.user_id else None
        permissions = (
            sorted(await permissions_for_user(self._users._db, user))
            if user is not None and base.account and base.access == "active"
            else []
        )
        return EmployeeDetailOut(
            **base.model_dump(),
            direct_reports=[employee_ref(r) for r in reports],
            device_count=device_count,
            permissions=permissions,
            hidden_sections=list(user.hidden_sections) if user else [],
        )
