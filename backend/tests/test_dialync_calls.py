"""Reading synced Dialync calls: the paged call list, the per-employee daily summary and each employee's Dialync state.
Scoped by role like every employee read, never across workspaces, and never showing a call matched to nobody.

Calls are written straight into the isolated test database. They are fixtures, never production data.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.models.dialync import DialyncCall
from app.repositories.dialync import DialyncCallFilter
from tests.conftest import CapturingEmailSender, register
from tests.org_helpers import Actor, Workspace, auth
from tests.test_dialync import FakeDialync, _agent, _call, _reload, _sync, _sync_state, configure

CALLS = "/integrations/dialync/calls"
SUMMARY = "/integrations/dialync/calls/summary"
BASE = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)  # 11:30 India time


def company_id_of(ws: Workspace) -> ObjectId:
    return ObjectId(ws.get("/companies/current").json()["id"])


def set_timezone(sync_db: Any, ws: Workspace, timezone: str) -> None:
    sync_db["companies"].update_one({"_id": company_id_of(ws)}, {"$set": {"timezone": timezone}})


def insert_call(
    sync_db: Any,
    company_id: ObjectId,
    employee_id: str | None,
    *,
    started_at: datetime = BASE,
    call_type: str = "outgoing",
    outcome: str | None = None,
    duration: int = 60,
    call_id: str | None = None,
) -> str:
    """One stored call; `employee_id=None` is a call whose agent matched nobody. Returns its WorkPulse id."""
    call = DialyncCall(
        company_id=company_id,
        dialync_call_id=call_id or uuid4().hex,
        dialync_agent_id="agent-1",
        employee_id=ObjectId(employee_id) if employee_id else None,
        agent_name="Agent One",
        call_type=call_type,
        outcome=outcome or call_type,
        started_at=started_at,
        duration_seconds=duration,
        remote_number_masked="+********3210",
    )
    sync_db["dialync_calls"].insert_one(call.to_document())
    return str(call.id)


def insert_many(sync_db: Any, company_id: ObjectId, employee_id: str, count: int, *, same_time: bool = False) -> list[str]:
    """`count` calls a minute apart (or all at once). Returns their ids, oldest first."""
    return [
        insert_call(sync_db, company_id, employee_id, started_at=BASE if same_time else BASE + timedelta(minutes=i))
        for i in range(count)
    ]


def calls(ws: Workspace, token: str | None = None, **params: Any) -> dict[str, Any]:
    response = ws.get(CALLS, token=token, **params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def summary(ws: Workspace, token: str | None = None, **params: Any) -> dict[str, Any]:
    response = ws.get(SUMMARY, token=token, **params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def state(ws: Workspace, employee_id: str, token: str | None = None) -> str:
    response = ws.get(f"/integrations/dialync/employees/{employee_id}", token=token)
    assert response.status_code == 200, response.text
    return str(response.json()["state"])


def ids_of(body: dict[str, Any]) -> list[str]:
    return [item["id"] for item in body["items"]]


def people_in(body: dict[str, Any]) -> set[str]:
    return {item["employee_id"] for item in body["items"]}


def second_workspace(client: TestClient, mail: CapturingEmailSender) -> Workspace:
    created = register(client, company_name="Calls Rival Co")
    token = str(created["access_token"])
    email = str(created["user"]["email"])  # type: ignore[index]
    listing = client.get("/api/employees", params={"search": email}, headers=auth(token)).json()
    actor = Actor(token, listing["items"][0]["id"], str(created["user"]["id"]), email)  # type: ignore[index]
    return Workspace(client, actor, mail)


# --- The call list: paging ----------------------------------------------------------------------------------------


def test_pages_are_newest_first_with_totals_and_no_gaps(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Pat Paged")["id"]
    newest_first = list(reversed(insert_many(sync_db, company_id_of(ws), person, 30)))

    first = calls(ws, page=1, page_size=10)
    assert (first["total"], first["pages"], first["page"], first["page_size"]) == (30, 3, 1, 10)
    assert ids_of(first) == newest_first[:10]
    walked = [cid for number in (1, 2, 3) for cid in ids_of(calls(ws, page=number, page_size=10))]
    assert walked == newest_first

    item = first["items"][0]
    assert (item["employee_id"], item["employee_name"]) == (person, "Pat Paged")
    assert (item["call_type"], item["outcome"], item["duration_seconds"], item["talk_seconds"]) == (
        "outgoing",
        "outgoing",
        60,
        60,
    )
    assert item["remote_number_masked"] == "+********3210"


def test_paging_defaults_limits_and_pages_past_the_end(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Dee Default")["id"]
    insert_many(sync_db, company_id_of(ws), person, 30)

    default = calls(ws)
    assert (default["page"], default["page_size"], default["total"], default["pages"]) == (1, 25, 30, 2)
    beyond = calls(ws, page=5, page_size=10)
    assert (beyond["items"], beyond["total"], beyond["pages"]) == ([], 30, 3)
    for params in ({"page_size": 101}, {"page_size": 0}, {"page": 0}, {"page": 10_001}):
        assert ws.get(CALLS, **params).status_code == 422, params


def test_calls_sharing_a_start_time_are_neither_skipped_nor_repeated(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Tie Breaker")["id"]
    ids = insert_many(sync_db, company_id_of(ws), person, 12, same_time=True)

    walked = [cid for number in (1, 2, 3) for cid in ids_of(calls(ws, page=number, page_size=5))]
    assert sorted(walked) == sorted(ids) and len(set(walked)) == 12


def _stages(plan: Any) -> list[str]:
    """Every stage name in a query plan (classic or slot-based explain output)."""
    if isinstance(plan, dict):
        own = [plan["stage"]] if isinstance(plan.get("stage"), str) else []
        return own + [s for value in plan.values() for s in _stages(value)]
    if isinstance(plan, list):
        return [s for value in plan for s in _stages(value)]
    return []


def test_call_pages_are_read_from_an_index_without_sorting(ws: Workspace, sync_db: Any) -> None:
    """At production volume a sort over every matching call took seconds; each page must come off an index."""
    company = company_id_of(ws)
    people = [ws.employee(name)["id"] for name in ("Ix Ann", "Ix Ben")]
    for person in people:
        insert_many(sync_db, company, person, 30)
    for _ in range(5):
        insert_call(sync_db, company, None)
    indexes = sync_db["dialync_calls"].index_information()
    assert {"company_call_recent", "company_employee_call_page"} <= set(indexes)

    shapes = {
        "workspace": DialyncCallFilter(None),
        "one employee": DialyncCallFilter([ObjectId(people[0])]),
        "several employees": DialyncCallFilter([ObjectId(p) for p in people]),
    }
    for label, flt in shapes.items():
        cursor = sync_db["dialync_calls"].find({**flt.to_query(), "company_id": company})
        plan = cursor.sort([("started_at", -1), ("_id", -1)]).limit(25).explain()["queryPlanner"]["winningPlan"]
        stages = _stages(plan)
        assert "SORT" not in stages and any(s == "IXSCAN" for s in stages), (label, stages)


def test_an_empty_list_is_one_empty_page(ws: Workspace) -> None:
    assert calls(ws) == {"items": [], "total": 0, "page": 1, "page_size": 25, "pages": 1}


# --- The call list: filters ---------------------------------------------------------------------------------------


def test_filter_by_employee_type_and_outcome(ws: Workspace, sync_db: Any) -> None:
    company = company_id_of(ws)
    ann = ws.employee("Ann Filter")["id"]
    ben = ws.employee("Ben Filter")["id"]
    ann_missed = insert_call(sync_db, company, ann, call_type="missed", duration=20)
    ann_unanswered = insert_call(sync_db, company, ann, call_type="outgoing", outcome="unanswered", duration=0)
    ann_out = insert_call(sync_db, company, ann, call_type="outgoing")
    insert_call(sync_db, company, ben, call_type="missed")
    insert_call(sync_db, company, ben, call_type="incoming")

    only_ann = calls(ws, employee_id=ann)
    assert (only_ann["total"], people_in(only_ann)) == (3, {ann})
    assert calls(ws, call_type="missed")["total"] == 2
    assert set(ids_of(calls(ws, employee_id=ann, call_type="outgoing"))) == {ann_unanswered, ann_out}
    unanswered = calls(ws, outcome="unanswered")
    assert (ids_of(unanswered), unanswered["total"]) == ([ann_unanswered], 1)
    missed = calls(ws, employee_id=ann, call_type="missed")
    assert ids_of(missed) == [ann_missed]
    assert missed["items"][0]["talk_seconds"] == 0  # a missed call's duration is ring time
    assert calls(ws, call_type="voicemail")["total"] == 0


def test_dates_are_whole_days_in_the_workspace_timezone(ws: Workspace, sync_db: Any) -> None:
    set_timezone(sync_db, ws, "Asia/Kolkata")
    company = company_id_of(ws)
    person = ws.employee("Ira India")["id"]
    late_7th = insert_call(sync_db, company, person, started_at=datetime(2026, 12, 7, 18, 0, tzinfo=UTC))  # 23:30
    early_8th = insert_call(sync_db, company, person, started_at=datetime(2026, 12, 7, 18, 45, tzinfo=UTC))  # 00:15
    on_9th = insert_call(sync_db, company, person, started_at=datetime(2026, 12, 9, 6, 0, tzinfo=UTC))

    assert ids_of(calls(ws, date_from="2026-12-08", date_to="2026-12-08")) == [early_8th]
    assert ids_of(calls(ws, date_to="2026-12-07")) == [late_7th]
    assert ids_of(calls(ws, date_from="2026-12-08")) == [on_9th, early_8th]
    assert calls(ws, date_from="2026-12-07", date_to="2026-12-09")["total"] == 3


def test_bad_filters_are_rejected(ws: Workspace) -> None:
    ended_first = ws.get(CALLS, date_from="2026-12-08", date_to="2026-12-07")
    assert (ended_first.status_code, ended_first.json()["error"]["code"]) == (400, "invalid_range")
    for params in ({"employee_id": "nope"}, {"call_type": "Incoming!"}, {"outcome": ""}, {"date_from": "07-12-2026"}):
        assert ws.get(CALLS, **params).status_code == 422, params
    unknown = ws.get(CALLS, employee_id=str(ObjectId()))
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "employee_not_found")


def test_calls_matched_to_nobody_are_never_listed_or_summarised(ws: Workspace, sync_db: Any) -> None:
    company = company_id_of(ws)
    person = ws.employee("Mo Matched")["id"]
    matched = insert_many(sync_db, company, person, 3)
    for _ in range(4):
        insert_call(sync_db, company, None)

    listed = calls(ws, page_size=100)
    assert (listed["total"], sorted(ids_of(listed))) == (3, sorted(matched))
    assert calls(ws, call_type="outgoing")["total"] == 3
    rows = summary(ws, date_from="2026-12-07", date_to="2026-12-07")["rows"]
    assert [(r["employee_id"], r["call_count"]) for r in rows] == [(person, 3)]


# --- Summary ------------------------------------------------------------------------------------------------------


def test_summary_counts_per_employee_and_local_day(ws: Workspace, sync_db: Any) -> None:
    set_timezone(sync_db, ws, "Asia/Kolkata")
    company = company_id_of(ws)
    ann = ws.employee("Ann Summary")["id"]
    bob = ws.employee("Bob Summary")["id"]
    day7 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)
    for call_type, outcome, duration in (
        ("incoming", None, 120),
        ("outgoing", None, 60),
        ("outgoing", "unanswered", 0),
        ("missed", None, 25),  # ring time: not talk time
        ("rejected", None, 10),  # ring time: not talk time
        ("blocked", None, 5),  # ring time, and not counted as missed
        ("unknown", None, 30),
    ):
        insert_call(sync_db, company, ann, started_at=day7, call_type=call_type, outcome=outcome, duration=duration)
    insert_call(sync_db, company, ann, started_at=datetime(2026, 12, 7, 19, 0, tzinfo=UTC), duration=45)  # 8th, 00:30
    insert_call(sync_db, company, bob, started_at=datetime(2026, 12, 8, 6, 0, tzinfo=UTC), call_type="incoming")
    insert_call(sync_db, company, bob, started_at=datetime(2026, 12, 10, 6, 0, tzinfo=UTC))  # outside the range

    body = summary(ws, date_from="2026-12-07", date_to="2026-12-08")

    assert (body["date_from"], body["date_to"], body["timezone"]) == ("2026-12-07", "2026-12-08", "Asia/Kolkata")
    keys = ("employee_name", "day", "call_count", "talk_seconds", "inbound_count", "outbound_count", "missed_count")
    assert [tuple(row[k] for k in keys) for row in body["rows"]] == [
        ("Ann Summary", "2026-12-08", 1, 45, 0, 1, 0),
        ("Bob Summary", "2026-12-08", 1, 60, 1, 0, 0),
        ("Ann Summary", "2026-12-07", 7, 210, 1, 2, 2),
    ]
    only_bob = summary(ws, date_from="2026-12-07", date_to="2026-12-10", employee_id=bob)["rows"]
    assert [(r["employee_id"], r["day"]) for r in only_bob] == [(bob, "2026-12-10"), (bob, "2026-12-08")]


def test_summary_needs_a_valid_range_of_at_most_92_days(ws: Workspace) -> None:
    assert ws.get(SUMMARY, date_from="2026-12-01").status_code == 422
    assert ws.get(SUMMARY, date_from="2026-09-07", date_to="2026-12-07").status_code == 200  # 92 days
    too_long = ws.get(SUMMARY, date_from="2026-09-06", date_to="2026-12-07")
    assert (too_long.status_code, too_long.json()["error"]["code"]) == (400, "range_too_long")
    backwards = ws.get(SUMMARY, date_from="2026-12-08", date_to="2026-12-07")
    assert (backwards.status_code, backwards.json()["error"]["code"]) == (400, "invalid_range")
    assert summary(ws, date_from="2026-12-07", date_to="2026-12-07")["rows"] == []


# --- Scope by role ------------------------------------------------------------------------------------------------


def test_each_role_sees_exactly_its_scope(ws: Workspace, sync_db: Any) -> None:
    company = company_id_of(ws)
    manager = ws.member("Max Manager", role="MANAGER")
    lead = ws.member("Lee Lead", role="TEAM_LEAD")
    employee = ws.member("Eve Employee")
    platform = ws.member("Sam Super")
    sync_db["users"].update_one({"_id": ObjectId(platform.user_id)}, {"$set": {"role": "SUPER_ADMIN"}})

    m_report = ws.employee("Ray Report", manager_employee_id=manager.employee_id)["id"]
    m_grand = ws.employee("Gus Grand", manager_employee_id=m_report)["id"]  # reporting tree, two levels down
    m_team = ws.team("Max Team", lead_employee_id=manager.employee_id)["id"]
    m_member = ws.employee("Tia Team", team_id=m_team)["id"]
    m_dept = ws.department("Max Dept", head_employee_id=manager.employee_id)["id"]
    m_dept_member = ws.employee("Del Dept", department_id=m_dept)["id"]

    l_report = ws.employee("Lou Report", manager_employee_id=lead.employee_id)["id"]
    l_team = ws.team("Lee Team", lead_employee_id=lead.employee_id)["id"]
    l_member = ws.employee("Lia Team", team_id=l_team)["id"]
    l_dept = ws.department("Lee Dept", head_employee_id=lead.employee_id)["id"]
    l_dept_member = ws.employee("Dan Dept", department_id=l_dept)["id"]  # team leads don't see headed departments

    outsider = ws.employee("Ola Outside")["id"]
    everyone = [
        ws.admin.employee_id, manager.employee_id, lead.employee_id, employee.employee_id, platform.employee_id,
        m_report, m_grand, m_member, m_dept_member, l_report, l_member, l_dept_member, outsider,
    ]  # fmt: skip
    for person in everyone:
        insert_call(sync_db, company, person)

    def seen(actor: Actor) -> set[str]:
        return people_in(calls(ws, token=actor.token, page_size=100))

    def summarised(actor: Actor) -> set[str]:
        rows = summary(ws, token=actor.token, date_from="2026-12-07", date_to="2026-12-07")["rows"]
        return {row["employee_id"] for row in rows}

    expected = {
        "COMPANY_ADMIN": (ws.admin, set(everyone)),
        "SUPER_ADMIN": (platform, set(everyone)),
        "MANAGER": (manager, {manager.employee_id, m_report, m_grand, m_member, m_dept_member}),
        "TEAM_LEAD": (lead, {lead.employee_id, l_report, l_member}),
        "EMPLOYEE": (employee, {employee.employee_id}),
    }
    for role, (actor, visible) in expected.items():
        assert seen(actor) == visible, role
        assert summarised(actor) == visible, role
        assert calls(ws, token=actor.token)["total"] == len(visible), role

    # Someone out of scope is not found, never forbidden, on every endpoint.
    for actor, hidden in ((manager, outsider), (lead, l_dept_member), (employee, manager.employee_id)):
        for path in (CALLS, SUMMARY):
            response = ws.get(path, token=actor.token, employee_id=hidden, date_from="2026-12-07", date_to="2026-12-07")
            assert response.status_code == 404, (path, hidden)
        assert ws.get(f"/integrations/dialync/employees/{hidden}", token=actor.token).status_code == 404
    assert calls(ws, token=manager.token, employee_id=m_grand)["total"] == 1
    assert calls(ws, token=employee.token, employee_id=employee.employee_id)["total"] == 1


def test_a_role_without_activity_access_sees_only_its_own_calls(ws: Workspace, sync_db: Any) -> None:
    """A custom role built on Manager without "View activity" keeps a manager's scope but, as for activity data,
    reads only its own calls. Whether someone is connected is profile information: scope alone decides."""
    company = company_id_of(ws)
    hr_permissions = ["EMPLOYEE_VIEW", "EMPLOYEE_MANAGE", "REPORT_VIEW", "REPORT_EXPORT"]
    created = ws.post("/roles", {"name": "HR Manager", "base_level": "MANAGER", "permissions": hr_permissions})
    assert created.status_code == 201, created.text
    hr = ws.member("Hana HR")
    assert ws.patch(f"/users/{hr.user_id}/role", {"role": "HR_MANAGER"}).status_code == 200
    report = ws.employee("Rae Report", manager_employee_id=hr.employee_id)["id"]
    own = insert_call(sync_db, company, hr.employee_id)
    insert_call(sync_db, company, report)

    listed = calls(ws, token=hr.token)
    assert (ids_of(listed), listed["total"]) == ([own], 1)
    rows = summary(ws, token=hr.token, date_from="2026-12-07", date_to="2026-12-07")["rows"]
    assert [r["employee_id"] for r in rows] == [hr.employee_id]
    assert calls(ws, token=hr.token, employee_id=hr.employee_id)["total"] == 1
    for path in (CALLS, SUMMARY):
        response = ws.get(path, token=hr.token, employee_id=report, date_from="2026-12-07", date_to="2026-12-07")
        assert response.status_code == 404, path
    assert state(ws, report, token=hr.token) == "not_connected"  # in scope: the state is visible
    # The same people under a real Manager role: the report's calls are visible.
    assert ws.patch(f"/users/{hr.user_id}/role", {"role": "MANAGER"}).status_code == 200
    assert people_in(calls(ws, token=hr.token)) == {hr.employee_id, report}


def test_a_signed_in_user_is_needed(client: TestClient) -> None:
    for path in (CALLS, SUMMARY, f"/integrations/dialync/employees/{ObjectId()}"):
        assert client.get(f"/api{path}").status_code == 401


# --- Tenant isolation ---------------------------------------------------------------------------------------------


def test_other_workspaces_calls_are_never_counted_or_shown(
    ws: Workspace, client: TestClient, sync_db: Any
) -> None:
    rival = second_workspace(client, ws.mail)
    mine = ws.employee("Mia Mine")["id"]
    theirs = rival.employee("Rita Rival")["id"]
    for i in range(4):
        insert_call(sync_db, company_id_of(ws), mine, call_id=f"shared-{i}")
    for i in range(6):
        insert_call(sync_db, company_id_of(rival), theirs, call_id=f"shared-{i}")  # same Dialync ids

    ours = calls(ws, page_size=100)
    assert (ours["total"], people_in(ours)) == (4, {mine})
    rivals = calls(rival, page_size=100)
    assert (rivals["total"], people_in(rivals)) == (6, {theirs})
    rows = summary(ws, date_from="2026-12-07", date_to="2026-12-07")["rows"]
    assert [(r["employee_id"], r["call_count"]) for r in rows] == [(mine, 4)]

    for path in (CALLS, SUMMARY):
        response = ws.get(path, employee_id=theirs, date_from="2026-12-07", date_to="2026-12-07")
        assert response.status_code == 404, path
    assert ws.get(f"/integrations/dialync/employees/{theirs}").status_code == 404


# --- Employee Dialync state ---------------------------------------------------------------------------------------


def test_states_follow_the_last_sync_not_the_configuration_alone(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = company_id_of(ws)
    ann = ws.employee("Ann Agent", employee_code="AG-001")["id"]
    bob = ws.employee("Bob Nobody", employee_code="AG-002")["id"]  # Dialync has no agent with this code
    cid = ws.employee("Cid Codeless")["id"]
    sync_db["employees"].update_one({"_id": ObjectId(cid)}, {"$set": {"employee_code": None}})  # legacy, no code

    # Not configured: nobody is connected.
    assert [state(ws, e) for e in (ann, bob, cid)] == ["not_connected", "not_connected", "no_code"]

    # Configured on the server but not synced yet: still nobody. The configuration alone proves nothing.
    configure(settings, monkeypatch, company)
    connection = _sync_state(client, company)
    assert [state(ws, e) for e in (ann, bob, cid)] == ["not_connected", "not_connected", "no_code"]

    fake = FakeDialync(agents=[_agent("a1", "ag-001"), _agent("a2", None)], calls=[_call("c1", "a1")])
    assert client.portal.call(_sync(client, settings, fake, company).sync_company, connection) is True  # type: ignore[union-attr]
    assert [state(ws, e) for e in (ann, bob, cid)] == ["connected", "not_connected", "no_code"]
    body = ws.get(f"/integrations/dialync/employees/{ann}").json()
    assert (body["employee_id"], body["last_sync_at"] is not None) == (ann, True)

    # Removing the configuration (or pointing it at another workspace) disconnects everyone here, without
    # touching their call history.
    monkeypatch.setattr(settings, "dialync_api_key", None)
    assert state(ws, ann) == "not_connected"
    assert calls(ws, employee_id=ann)["total"] == 1
    configure(settings, monkeypatch, ObjectId())
    assert state(ws, ann) == "not_connected"
    configure(settings, monkeypatch, company)
    assert state(ws, ann) == "connected"

    # A new code isn't connected until a sync matches it.
    sync_db["employees"].update_one({"_id": ObjectId(ann)}, {"$set": {"employee_code": "AG-009"}})
    assert state(ws, ann) == "not_connected"
    sync_db["employees"].update_one({"_id": ObjectId(ann)}, {"$set": {"employee_code": "AG-001"}})
    assert state(ws, ann) == "connected"


def test_legacy_lower_case_codes_still_connect(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = ws.employee("Lena Legacy", employee_code="AG-100")["id"]
    sync_db["employees"].update_one({"_id": ObjectId(person)}, {"$set": {"employee_code": "ag-100"}})
    company = company_id_of(ws)
    configure(settings, monkeypatch, company)
    connection = _sync_state(client, company)
    fake = FakeDialync(agents=[_agent("a1", "AG-100")], calls=[])
    client.portal.call(_sync(client, settings, fake, company).sync_company, connection)  # type: ignore[union-attr]

    assert state(ws, person) == "connected"
    saved = _reload(client, connection)
    assert [(a["agent_id"], a["employee_code"]) for a in saved.matched_agents] == [("a1", "AG-100")]


def test_employees_see_their_own_state_only(ws: Workspace) -> None:
    employee = ws.member("Eve Employee")
    other = ws.employee("Oz Other")["id"]

    assert state(ws, employee.employee_id, token=employee.token) == "not_connected"
    assert ws.get(f"/integrations/dialync/employees/{other}", token=employee.token).status_code == 404
    assert ws.get("/integrations/dialync/employees/not-an-id").status_code == 404
