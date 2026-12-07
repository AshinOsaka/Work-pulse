"""Phase 2: organisation management — employees, structure, scope, tenancy, roles."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.conftest import register, unique_email, unique_employee_code
from tests.org_helpers import Workspace, auth

# --------------------------------------------------------------------------- creation


def test_registration_creates_admin_employee(ws: Workspace) -> None:
    detail = ws.get(f"/employees/{ws.admin.employee_id}").json()
    assert detail["access"] == "active"
    assert detail["account"]["role"] == "COMPANY_ADMIN"
    assert "USER_MANAGE" in detail["permissions"]


def test_create_employee_with_relations(ws: Workspace) -> None:
    engineering = ws.department("Engineering")
    platform = ws.team("Platform", department_id=engineering["id"])
    created = ws.employee(
        "Grace Hopper",
        job_title="Staff Engineer",
        employee_code="EMP-001",
        team_id=platform["id"],
        manager_employee_id=ws.admin.employee_id,
        hired_on="2024-03-01",
        timezone="Europe/London",
    )
    assert created["team"]["name"] == "Platform"
    # The department is inferred from the team.
    assert created["department"]["name"] == "Engineering"
    assert created["manager"]["id"] == ws.admin.employee_id
    assert created["hired_on"] == "2024-03-01"
    assert created["access"] == "none"
    manager = ws.get(f"/employees/{ws.admin.employee_id}").json()
    assert created["id"] in [r["id"] for r in manager["direct_reports"]]


def test_create_employee_validation(ws: Workspace) -> None:
    sales = ws.department("Sales")
    support = ws.department("Support")
    team = ws.team("Inbound", department_id=sales["id"])

    invalid = ws.post("/employees", {"full_name": "X", "email": "nope"})
    assert invalid.status_code == 422
    messages = {d["field"]: d["message"] for d in invalid.json()["error"]["details"]}
    # Messages are written for end users, not developers.
    assert messages["full_name"] == "Must be at least 2 characters."
    assert messages["email"] == "Enter a valid email address."

    mismatch = ws.post(
        "/employees",
        {
            "full_name": "Ann Lee",
            "email": unique_email(),
            "employee_code": unique_employee_code(),
            "department_id": support["id"],
            "team_id": team["id"],
        },
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["error"]["code"] == "team_department_mismatch"

    missing = ws.post(
        "/employees",
        {
            "full_name": "Ann Lee",
            "email": unique_email(),
            "employee_code": unique_employee_code(),
            "department_id": "0" * 24,
        },
    )
    assert missing.json()["error"]["code"] == "invalid_department"

    first = ws.employee("Dup Person", employee_code="E-42")
    dup_email = ws.post(
        "/employees",
        {"full_name": "Other", "email": first["email"].upper(), "employee_code": unique_employee_code()},
    )
    assert dup_email.status_code == 409
    assert dup_email.json()["error"]["code"] == "employee_email_taken"
    dup_code = ws.post("/employees", {"full_name": "Other", "email": unique_email(), "employee_code": "E-42"})
    assert dup_code.json()["error"]["code"] == "employee_code_taken"


def test_employee_timezone_defaults_to_workspace(ws: Workspace) -> None:
    ws.patch("/companies/current", {"timezone": "Asia/Tokyo"})
    assert ws.employee("Tz Default")["timezone"] == "Asia/Tokyo"
    assert ws.employee("Tz Explicit", timezone="Europe/Paris")["timezone"] == "Europe/Paris"


def test_manager_cycles_are_rejected(ws: Workspace) -> None:
    a = ws.employee("Alpha Lead")
    b = ws.employee("Beta Report", manager_employee_id=a["id"])
    c = ws.employee("Gamma Report", manager_employee_id=b["id"])
    cycle = ws.patch(f"/employees/{a['id']}", {"manager_employee_id": c["id"]})
    assert cycle.status_code == 400
    assert cycle.json()["error"]["code"] == "manager_cycle"
    self_managed = ws.patch(f"/employees/{a['id']}", {"manager_employee_id": a["id"]})
    assert self_managed.json()["error"]["code"] == "invalid_manager"


# --------------------------------------------------------------------------- listing


def test_listing_search_filter_sort_paginate(ws: Workspace) -> None:
    ops = ws.department("Operations")
    lead = ws.employee("Zed Manager", department_id=ops["id"])
    names = ["Amy Adams", "Bob Brown", "Cara Cole", "Dan Dorsey", "Eve Evans"]
    for name in names:
        ws.employee(name, department_id=ops["id"], manager_employee_id=lead["id"], job_title="Analyst")
    on_leave = ws.employee("Fay Field", job_title="Analyst")
    ws.post(f"/employees/{on_leave['id']}/status", {"status": "on_leave"})

    page1 = ws.get("/employees", department_id=ops["id"], page_size=4).json()
    assert page1["total"] == 6 and page1["pages"] == 2 and len(page1["items"]) == 4
    assert [e["full_name"] for e in page1["items"]] == ["Amy Adams", "Bob Brown", "Cara Cole", "Dan Dorsey"]
    page2 = ws.get("/employees", department_id=ops["id"], page_size=4, page=2).json()
    assert [e["full_name"] for e in page2["items"]] == ["Eve Evans", "Zed Manager"]

    desc = ws.get("/employees", department_id=ops["id"], sort="full_name", order="desc", page_size=1).json()
    assert desc["items"][0]["full_name"] == "Zed Manager"

    assert ws.get("/employees", search="cara").json()["total"] == 1
    assert ws.get("/employees", manager_id=lead["id"]).json()["total"] == 5
    analysts = ws.get("/employees", search="analyst", status=["on_leave"]).json()
    assert [e["full_name"] for e in analysts["items"]] == ["Fay Field"]
    both = ws.client.get(
        "/api/employees?status=active&status=on_leave&search=analyst", headers=auth(ws.admin.token)
    ).json()
    assert both["total"] == 6

    managers = ws.get("/employees/managers").json()
    assert lead["id"] in [m["id"] for m in managers]
    assert ws.get("/employees", sort="bogus").status_code == 422
    assert ws.get("/employees", page_size=1000).status_code == 422


# --------------------------------------------------------------------------- invitations & status


def test_invitation_flow(ws: Workspace) -> None:
    employee = ws.employee("Ivy Invite", invite=True, role="TEAM_LEAD")
    assert employee["access"] == "invited"
    token = ws.mail.last_token()

    login = ws.client.post("/api/auth/login", json={"email": employee["email"], "password": "anything-1234"})
    assert login.status_code == 401  # no password yet: indistinguishable from bad credentials

    preview = ws.client.get(f"/api/auth/invitations/{token}").json()
    assert preview["email"] == employee["email"] and preview["company_name"] == "Org Test Co"

    accepted = ws.client.post(
        "/api/auth/invitations/accept", json={"token": token, "password": "Accepted1Pass"}
    )
    assert accepted.status_code == 200
    assert accepted.json()["user"]["role"] == "TEAM_LEAD"
    assert accepted.json()["user"]["email_verified"] is True
    again = ws.client.post("/api/auth/invitations/accept", json={"token": token, "password": "Accepted1Pass"})
    assert again.status_code == 400

    detail = ws.get(f"/employees/{employee['id']}").json()
    assert detail["access"] == "active"
    resend = ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"})
    assert resend.json()["error"]["code"] == "account_exists"


def test_resend_invitation_invalidates_previous_link(ws: Workspace) -> None:
    employee = ws.employee("Rex Resend")
    assert ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"}).status_code == 200
    first = ws.mail.last_token()
    assert ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"}).status_code == 200
    second = ws.mail.last_token()
    assert ws.client.get(f"/api/auth/invitations/{first}").status_code == 400
    assert ws.client.get(f"/api/auth/invitations/{second}").status_code == 200


def test_cancel_invitation_returns_to_no_account_and_kills_the_link(ws: Workspace) -> None:
    employee = ws.employee("Ira Invited")
    assert ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"}).status_code == 200
    link = ws.mail.last_token()
    assert ws.get(f"/employees/{employee['id']}").json()["access"] == "invited"

    # A manager without account rights can't cancel it.
    manager = ws.member("Mo Manager", role="MANAGER")
    assert (
        ws.post(f"/employees/{employee['id']}/cancel-invitation", {}, token=manager.token).status_code == 403
    )

    cancelled = ws.post(f"/employees/{employee['id']}/cancel-invitation", {})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["access"] == "none"
    assert ws.client.get(f"/api/auth/invitations/{link}").status_code == 400  # the e-mailed link is dead
    assert ws.get(f"/employees/{employee['id']}").json()["status"] == "active"  # still an employee

    # Nothing left to cancel; inviting again later still works.
    again = ws.post(f"/employees/{employee['id']}/cancel-invitation", {})
    assert again.status_code == 409 and again.json()["error"]["code"] == "no_pending_invitation"
    assert ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"}).status_code == 200
    assert ws.get(f"/employees/{employee['id']}").json()["access"] == "invited"


def test_termination_revokes_access_and_reactivation_restores_it(ws: Workspace) -> None:
    member = ws.member("Tom Term")
    assert ws.get("/auth/me", token=member.token).status_code == 200

    terminated = ws.post(f"/employees/{member.employee_id}/status", {"status": "terminated"})
    assert terminated.status_code == 200
    assert terminated.json()["access"] == "deactivated"
    assert ws.get("/auth/me", token=member.token).status_code == 401
    relogin = ws.client.post("/api/auth/login", json={"email": member.email, "password": "Member1Password"})
    assert relogin.status_code == 403

    restored = ws.post(f"/employees/{member.employee_id}/status", {"status": "active"})
    assert restored.json()["access"] == "active"
    relogin = ws.client.post("/api/auth/login", json={"email": member.email, "password": "Member1Password"})
    assert relogin.status_code == 200

    own = ws.post(f"/employees/{ws.admin.employee_id}/status", {"status": "terminated"})
    assert own.json()["error"]["code"] == "cannot_change_own_status"


def test_permanent_delete_removes_employee_account_and_data(ws: Workspace, sync_db: Any) -> None:
    import uuid as _uuid
    from datetime import UTC, datetime, timedelta

    from bson import ObjectId

    from tests.test_activity_tracking import segment
    from tests.test_agent_api import enrol_member, event

    member, agent = enrol_member(ws, "Del Dan")
    session = str(_uuid.uuid4())
    agent.events(event("session.started", session_id=session))
    agent.events(segment(datetime.now(UTC) - timedelta(minutes=5), 120))
    emp = ObjectId(member.employee_id)
    db = sync_db
    assert db["activity_segments"].count_documents({"employee_id": emp}) > 0
    assert db["devices"].count_documents({"employee_id": emp}) > 0

    # You can't delete your own record.
    assert ws.delete(f"/employees/{ws.admin.employee_id}").status_code == 400

    # Safety step: an active employee can't be deleted; terminate first (their data is untouched meanwhile).
    refused = ws.delete(f"/employees/{member.employee_id}")
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "terminate_first"
    assert db["activity_segments"].count_documents({"employee_id": emp}) > 0
    assert ws.post(f"/employees/{member.employee_id}/status", {"status": "terminated"}).status_code == 200

    assert ws.delete(f"/employees/{member.employee_id}").status_code == 204
    assert ws.get(f"/employees/{member.employee_id}").status_code == 404
    # The account is gone: it can no longer sign in.
    relogin = ws.client.post("/api/auth/login", json={"email": member.email, "password": "Member1Password"})
    assert relogin.status_code in (401, 403)
    # Every trace of the employee's data is removed.
    for name in ("activity_segments", "activity_daily", "work_sessions", "agent_events", "devices", "employees"):
        key = "_id" if name == "employees" else "employee_id"
        assert db[name].count_documents({key: emp}) == 0, name
    assert db["users"].count_documents({"email": member.email}) == 0


def test_permanent_delete_also_removes_claims_logs_summaries_and_live_history(
    ws: Workspace, sync_db: Any
) -> None:
    from datetime import UTC, datetime

    from bson import ObjectId

    from tests.test_agent_api import enrol_member

    member, _agent = enrol_member(ws, "Gone Gita")
    other, _other_agent = enrol_member(ws, "Stays Sam")
    emp, keep = ObjectId(member.employee_id), ObjectId(other.employee_id)
    cid = sync_db["employees"].find_one({"_id": emp})["company_id"]
    now = datetime.now(UTC)
    per_employee = (
        "time_claims",
        "daily_summaries",
        "device_connections",
        "usb_file_reports",
        "automation_checks",
        "auto_report_snapshots",
        "auto_report_alert_log",
        "screenshot_requests",
        "live_sessions",
    )
    for name in per_employee:
        for who in (emp, keep):
            # Unique ids for the fields some of these tables index uniquely (check_id, key, connection_id, …).
            unique = {
                f: str(ObjectId()) for f in ("check_id", "key", "connection_id", "event_id", "request_id")
            }
            sync_db[name].insert_one(
                {"company_id": cid, "employee_id": who, "created_at": now, "day": str(who), **unique}
            )
    live = sync_db["live_sessions"].find_one({"employee_id": emp})["_id"]
    kept_live = sync_db["live_sessions"].find_one({"employee_id": keep})["_id"]
    for session in (live, kept_live):
        sync_db["live_session_events"].insert_one(
            {"company_id": cid, "session_id": session, "timestamp": now}
        )
    sync_db["auto_report_deliveries"].insert_one(
        {"company_id": cid, "employee_ids": [emp, keep], "sent_at": now, "status": "sent"}
    )

    ws.post(f"/employees/{member.employee_id}/status", {"status": "terminated"})
    assert ws.delete(f"/employees/{member.employee_id}").status_code == 204

    for name in per_employee:
        assert sync_db[name].count_documents({"employee_id": emp}) == 0, name
        assert sync_db[name].count_documents({"employee_id": keep}) == 1, name  # nobody else's data goes
    assert sync_db["live_session_events"].count_documents({"session_id": live}) == 0
    assert sync_db["live_session_events"].count_documents({"session_id": kept_live}) == 1
    assert sync_db["auto_report_deliveries"].find_one({"company_id": cid})["employee_ids"] == [keep]


# --------------------------------------------------------------------------- authorization & scope


def test_employee_role_permissions(ws: Workspace) -> None:
    member = ws.member("Emma Employee")
    other = ws.employee("Other Person")

    assert ws.get("/employees", token=member.token).status_code == 403
    assert ws.get("/departments", token=member.token).status_code == 403
    assert ws.get("/people/summary", token=member.token).status_code == 403
    assert ws.get(f"/employees/{member.employee_id}", token=member.token).status_code == 200
    # Out-of-scope records are reported as not found (no existence disclosure).
    assert ws.get(f"/employees/{other['id']}", token=member.token).status_code == 404
    assert (
        ws.post(
            "/employees", {"full_name": "New Hire", "email": unique_email()}, token=member.token
        ).status_code
        == 403
    )
    assert (
        ws.patch(f"/employees/{member.employee_id}", {"job_title": "CEO"}, token=member.token).status_code
        == 403
    )
    assert ws.get("/users", token=member.token).status_code == 403


def test_manager_sees_only_reporting_tree_and_headed_department(ws: Workspace) -> None:
    manager = ws.member("Mia Manager", role="MANAGER")
    direct = ws.employee("Dee Direct", manager_employee_id=manager.employee_id)
    indirect = ws.employee("Ian Indirect", manager_employee_id=direct["id"])
    outsider = ws.employee("Oscar Outsider")

    listing = ws.get("/employees", token=manager.token, page_size=100).json()
    visible = {e["id"] for e in listing["items"]}
    assert visible == {manager.employee_id, direct["id"], indirect["id"]}
    assert ws.get(f"/employees/{indirect['id']}", token=manager.token).status_code == 200
    assert ws.get(f"/employees/{outsider['id']}", token=manager.token).status_code == 404
    assert ws.get(f"/employees/{outsider['id']}/devices", token=manager.token).status_code == 404

    # Managers can view but not manage employees.
    assert (
        ws.post("/employees", {"full_name": "Nope", "email": unique_email()}, token=manager.token).status_code
        == 403
    )
    assert (
        ws.post(
            f"/employees/{direct['id']}/status", {"status": "terminated"}, token=manager.token
        ).status_code
        == 403
    )

    # Heading a department brings its members into scope.
    finance = ws.department("Finance", head_employee_id=manager.employee_id)
    ws.patch(f"/employees/{outsider['id']}", {"department_id": finance["id"]})
    assert ws.get(f"/employees/{outsider['id']}", token=manager.token).status_code == 200
    summary = ws.get("/people/summary", token=manager.token).json()
    assert summary["total"] == 4


def test_team_lead_scope(ws: Workspace) -> None:
    lead = ws.member("Liam Lead", role="TEAM_LEAD")
    squad = ws.team("Squad", lead_employee_id=lead.employee_id)
    member = ws.employee("Sam Squad", team_id=squad["id"])
    stranger = ws.employee("Stan Stranger")

    visible = {e["id"] for e in ws.get("/employees", token=lead.token).json()["items"]}
    assert visible == {lead.employee_id, member["id"]}
    assert ws.get(f"/employees/{stranger['id']}", token=lead.token).status_code == 404


# --------------------------------------------------------------------------- tenant isolation


def test_tenant_isolation(ws: Workspace, client: TestClient) -> None:
    dept = ws.department("Secret Dept")
    team = ws.team("Secret Team", department_id=dept["id"])
    target = ws.member("Tara Target", team_id=team["id"])
    device = ws.post(f"/employees/{target.employee_id}/devices", {"name": "Tara laptop"}).json()

    other = register(client, company_name="Rival Corp")
    rival = str(other["access_token"])

    assert ws.get(f"/employees/{target.employee_id}", token=rival).status_code == 404
    assert ws.patch(f"/employees/{target.employee_id}", {"job_title": "Spy"}, token=rival).status_code == 404
    assert (
        ws.post(f"/employees/{target.employee_id}/status", {"status": "terminated"}, token=rival).status_code
        == 404
    )
    assert ws.get(f"/employees/{target.employee_id}/devices", token=rival).status_code == 404
    assert ws.post(f"/devices/{device['id']}/revoke", {}, token=rival).status_code == 404
    assert ws.get(f"/departments/{dept['id']}", token=rival).status_code == 404
    assert ws.client.delete(f"/api/teams/{team['id']}", headers=auth(rival)).status_code == 404
    assert ws.patch(f"/users/{target.user_id}/role", {"role": "MANAGER"}, token=rival).status_code == 404

    listing = ws.get("/employees", token=rival, page_size=100).json()
    assert target.employee_id not in {e["id"] for e in listing["items"]}
    assert listing["total"] == 1  # only the rival's own admin
    assert ws.get("/departments", token=rival).json() == []

    # Foreign references cannot be attached to the rival's records either.
    foreign_ref = ws.post(
        "/employees",
        {
            "full_name": "Cross Ref",
            "email": unique_email(),
            "employee_code": unique_employee_code(),
            "department_id": dept["id"],
        },
        token=rival,
    )
    assert foreign_ref.json()["error"]["code"] == "invalid_department"
    foreign_manager = ws.post(
        "/employees",
        {
            "full_name": "Cross Ref",
            "email": unique_email(),
            "employee_code": unique_employee_code(),
            "manager_employee_id": target.employee_id,
        },
        token=rival,
    )
    assert foreign_manager.json()["error"]["code"] == "invalid_manager"


# --------------------------------------------------------------------------- roles


def test_role_management(ws: Workspace) -> None:
    member = ws.member("Rita Role")
    assert ws.get("/auth/me", token=member.token).json()["permissions"] == []

    promoted = ws.patch(f"/users/{member.user_id}/role", {"role": "MANAGER"})
    assert promoted.status_code == 200 and promoted.json()["role"] == "MANAGER"
    # Role changes apply on the very next request.
    assert "EMPLOYEE_VIEW" in ws.get("/auth/me", token=member.token).json()["permissions"]
    assert (
        ws.patch(f"/users/{ws.admin.user_id}/role", {"role": "EMPLOYEE"}, token=member.token).status_code
        == 403
    )

    own = ws.patch(f"/users/{ws.admin.user_id}/role", {"role": "MANAGER"})
    assert own.json()["error"]["code"] == "cannot_change_own_role"
    platform = ws.patch(f"/users/{member.user_id}/role", {"role": "SUPER_ADMIN"})
    assert platform.status_code == 403 and platform.json()["error"]["code"] == "role_not_assignable"

    # A second admin can be appointed and can then manage the first.
    second_admin = ws.member("Adam Admin", role="COMPANY_ADMIN")
    demote = ws.patch(f"/users/{ws.admin.user_id}/role", {"role": "MANAGER"}, token=second_admin.token)
    assert demote.status_code == 200

    users = ws.get("/users", token=second_admin.token, role="MANAGER").json()
    assert {u["email"] for u in users["items"]} == {member.email, ws.admin.email}


def test_invite_requires_user_manage_and_assignable_role(ws: Workspace) -> None:
    manager = ws.member("Max Manager", role="MANAGER")
    employee = ws.employee("Ned New")
    forbidden = ws.post(f"/employees/{employee['id']}/invite", {"role": "EMPLOYEE"}, token=manager.token)
    assert forbidden.status_code == 403
    too_high = ws.post(
        "/employees",
        {
            "full_name": "Sue Super",
            "email": unique_email(),
            "employee_code": unique_employee_code(),
            "invite": True,
            "role": "SUPER_ADMIN",
        },
    )
    assert too_high.json()["error"]["code"] == "role_not_assignable"


def test_admin_can_change_login_email(ws: Workspace) -> None:
    member = ws.member("Edie Email")
    new_email = unique_email("edie-new")
    updated = ws.patch(f"/employees/{member.employee_id}", {"email": new_email})
    assert updated.status_code == 200, updated.text
    assert updated.json()["email"] == new_email
    # The sign-in email moves with it: the old address stops working, the new one signs in.
    old = ws.client.post("/api/auth/login", json={"email": member.email, "password": "Member1Password"})
    assert old.status_code == 401
    new = ws.client.post("/api/auth/login", json={"email": new_email, "password": "Member1Password"})
    assert new.status_code == 200


def test_admin_change_email_rejects_duplicate(ws: Workspace) -> None:
    taken = ws.member("Ava One")
    other = ws.member("Bob Two")
    dup = ws.patch(f"/employees/{other.employee_id}", {"email": taken.email})
    assert dup.status_code == 409


def test_admin_can_trigger_password_reset(ws: Workspace) -> None:
    member = ws.member("Rhea Reset")
    resp = ws.post(f"/employees/{member.employee_id}/reset-password", {})
    assert resp.status_code == 204, resp.text
    token = ws.mail.last_token()
    done = ws.client.post("/api/auth/reset-password", json={"token": token, "password": "FreshPass123"})
    assert done.status_code == 200, done.text
    # The new password works; the old one no longer does.
    old = ws.client.post("/api/auth/login", json={"email": member.email, "password": "Member1Password"})
    assert old.status_code == 401
    new = ws.client.post("/api/auth/login", json={"email": member.email, "password": "FreshPass123"})
    assert new.status_code == 200


def test_reset_password_needs_active_account_and_user_manage(ws: Workspace) -> None:
    pending = ws.employee("Pat Pending")
    nope = ws.post(f"/employees/{pending['id']}/reset-password", {})
    assert nope.status_code == 409
    assert nope.json()["error"]["code"] == "no_active_account"

    member = ws.member("Mia Member")
    manager = ws.member("Max Manager", role="MANAGER")
    forbidden = ws.post(f"/employees/{member.employee_id}/reset-password", {}, token=manager.token)
    assert forbidden.status_code == 403


# --------------------------------------------------------------------------- structure, devices, company


def test_departments_and_teams(ws: Workspace) -> None:
    eng = ws.department("Engineering Core", description="Builds things")
    dup = ws.post("/departments", {"name": "engineering core"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "department_name_taken"

    research = ws.department("Research")
    team = ws.team("Compilers", department_id=eng["id"])
    member = ws.employee("Ken Compiler", team_id=team["id"])
    assert member["department"]["id"] == eng["id"]

    departments = {d["name"]: d for d in ws.get("/departments").json()}
    assert departments["Engineering Core"]["employee_count"] == 1
    assert departments["Engineering Core"]["team_count"] == 1

    assert (
        ws.client.delete(f"/api/departments/{eng['id']}", headers=auth(ws.admin.token)).json()["error"][
            "code"
        ]
        == "department_in_use"
    )
    assert (
        ws.client.delete(f"/api/teams/{team['id']}", headers=auth(ws.admin.token)).json()["error"]["code"]
        == "team_in_use"
    )

    moved = ws.patch(f"/teams/{team['id']}", {"department_id": research["id"]})
    assert moved.json()["department"]["id"] == research["id"]
    assert ws.get(f"/employees/{member['id']}").json()["department"]["id"] == research["id"]

    ws.patch(f"/employees/{member['id']}", {"team_id": None, "department_id": None})
    assert ws.client.delete(f"/api/teams/{team['id']}", headers=auth(ws.admin.token)).status_code == 204
    assert ws.client.delete(f"/api/departments/{eng['id']}", headers=auth(ws.admin.token)).status_code == 204
    assert ws.get(f"/departments/{eng['id']}").status_code == 404


def test_same_team_name_in_different_departments(ws: Workspace) -> None:
    air = ws.department("Air Travels")
    connect = ws.department("Connect")
    visa_air = ws.team("Visa", department_id=air["id"])
    visa_connect = ws.team("Visa", department_id=connect["id"])  # allowed: another department
    assert visa_air["id"] != visa_connect["id"]

    # Still only once inside one department (any letter case), on create and on move.
    dup = ws.post("/teams", {"name": "visa", "department_id": air["id"]})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "team_name_taken"
    assert "in this department" in dup.json()["error"]["message"]
    other = ws.team("Insurance", department_id=connect["id"])
    renamed = ws.patch(f"/teams/{other['id']}", {"name": "VISA"})
    assert renamed.status_code == 409

    # Each one keeps its own people.
    pranav = ws.employee("Pranav Connect", team_id=visa_connect["id"])
    assert pranav["team"]["id"] == visa_connect["id"] and pranav["department"]["id"] == connect["id"]


def test_device_registration_foundation(ws: Workspace) -> None:
    member = ws.member("Dora Device")
    registered = ws.post(
        f"/employees/{member.employee_id}/devices",
        {"name": "Dora's laptop", "hostname": "DORA-PC", "os": "windows"},
    )
    assert registered.status_code == 201
    body = registered.json()
    assert body["status"] == "pending"
    assert body["enrollment_code"].startswith("WP-") and len(body["enrollment_code"]) == 17

    own = ws.get(f"/employees/{member.employee_id}/devices", token=member.token).json()
    assert [d["id"] for d in own] == [body["id"]]
    assert "enrollment_code" not in own[0]
    assert (
        ws.post(f"/employees/{member.employee_id}/devices", {"name": "Mine"}, token=member.token).status_code
        == 403
    )

    revoked = ws.post(f"/devices/{body['id']}/revoke", {})
    assert revoked.json()["status"] == "revoked"
    assert ws.get(f"/employees/{member.employee_id}").json()["device_count"] == 0


def test_company_profile_update(ws: Workspace) -> None:
    updated = ws.patch(
        "/companies/current", {"name": "Org Test Renamed", "timezone": "America/New_York", "size": "51-200"}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Org Test Renamed" and updated.json()["timezone"] == "America/New_York"
    assert ws.patch("/companies/current", {"timezone": "Mars/Base"}).status_code == 422
    member = ws.member("Paul Policy")
    assert ws.patch("/companies/current", {"name": "Hijack"}, token=member.token).status_code == 403


def test_customer_systems_carry_departments(ws: Workspace) -> None:
    ticketing = ws.department("Ticketing")
    visa = ws.department("Visa")
    saved = ws.patch(
        "/companies/current",
        {
            "customer_systems": [
                {
                    "label": "OsakaConnect",
                    "kind": "website",
                    "pattern": "crmosakagroup.com",
                    "department_ids": [ticketing["id"], visa["id"], ticketing["id"]],
                },
                {"label": "Telephony", "kind": "app", "pattern": "dialer.exe"},
                # Older clients still send a single department_id.
                {"label": "Legacy", "kind": "website", "pattern": "legacy.com", "department_id": visa["id"]},
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    systems = {s["label"]: s for s in saved.json()["customer_systems"]}
    assert systems["OsakaConnect"]["department_ids"] == [ticketing["id"], visa["id"]]  # de-duplicated
    assert systems["Telephony"]["department_ids"] == []  # = All departments
    assert systems["Legacy"]["department_ids"] == [visa["id"]]
    assert all("department_id" not in s for s in systems.values())

    # An unknown department is rejected.
    bad = ws.patch(
        "/companies/current",
        {
            "customer_systems": [
                {"label": "X", "kind": "website", "pattern": "x.com", "department_ids": [ticketing["id"], "0" * 24]}
            ]
        },
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "invalid_department"


def test_stored_single_department_is_migrated_on_read(ws: Workspace, sync_db: Any) -> None:
    from bson import ObjectId

    dept = ws.department("Support")
    company_id = ObjectId(ws.get("/companies/current").json()["id"])
    # Simulate a record saved before multiple departments existed.
    sync_db["companies"].update_one(
        {"_id": company_id},
        {"$set": {"customer_systems": [{"label": "Old", "kind": "website", "pattern": "old.com", "department_id": dept["id"]}]}},
    )
    (system,) = ws.get("/companies/current").json()["customer_systems"]
    assert system["department_ids"] == [dept["id"]]
    assert system["service_type"] is None


def test_customer_systems_carry_service_type(ws: Workspace) -> None:
    saved = ws.patch(
        "/companies/current",
        {
            "customer_systems": [
                {"label": "Visa portal", "kind": "website", "pattern": "visa.example.com", "service_type": "visa"},
                {"label": "Dialer", "kind": "app", "pattern": "dialer.exe"},
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    systems = {s["label"]: s for s in saved.json()["customer_systems"]}
    assert systems["Visa portal"]["service_type"] == "visa"
    assert systems["Dialer"]["service_type"] is None
    # Persisted, not just echoed.
    again = {s["label"]: s for s in ws.get("/companies/current").json()["customer_systems"]}
    assert again["Visa portal"]["service_type"] == "visa"

    bad = ws.patch(
        "/companies/current",
        {"customer_systems": [{"label": "X", "kind": "website", "pattern": "x.com", "service_type": "hotels"}]},
    )
    assert bad.status_code == 422


def test_admin_sets_hidden_dashboard_sections(ws: Workspace) -> None:
    member = ws.member("Hide Harry", role="MANAGER")
    resp = ws.put(
        f"/employees/{member.employee_id}/access",
        {"hidden_sections": ["reports", "activity", "bogus"]},
    )
    assert resp.status_code == 200, resp.text
    # Unknown keys dropped; kept in catalogue order.
    assert resp.json()["hidden_sections"] == ["activity", "reports"]

    # The person's own session reflects it.
    me = ws.get("/auth/me", token=member.token).json()
    assert set(me["user"]["hidden_sections"]) == {"activity", "reports"}

    # Clearing removes all.
    cleared = ws.put(f"/employees/{member.employee_id}/access", {"hidden_sections": []})
    assert cleared.json()["hidden_sections"] == []


def test_hidden_sections_need_account_and_user_manage(ws: Workspace) -> None:
    pending = ws.employee("Nora NoAccount")
    nope = ws.put(f"/employees/{pending['id']}/access", {"hidden_sections": ["activity"]})
    assert nope.status_code == 409
    assert nope.json()["error"]["code"] == "no_active_account"

    target = ws.member("Tilly Target")
    manager = ws.member("Max Manager", role="MANAGER")
    forbidden = ws.put(
        f"/employees/{target.employee_id}/access", {"hidden_sections": ["activity"]}, token=manager.token
    )
    assert forbidden.status_code == 403


def test_people_summary(ws: Workspace) -> None:
    hr = ws.department("People Ops")
    ws.employee("Hana Hr", department_id=hr["id"])
    ws.employee("Pending Pete", invite=True)
    summary = ws.get("/people/summary").json()
    assert summary["total"] == 3
    assert summary["pending_invitations"] == 1
    assert {"name": "People Ops", "count": 1, "id": hr["id"]} in summary["departments"]
    assert summary["by_status"]["active"] == 3
