"""The session log, one page at a time: page and page_size, totals, scope, tenancy and authorisation.

Sessions are written straight into the isolated test database. They are fixtures, never production data.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from bson import ObjectId
from fastapi.testclient import TestClient

from app.models.live import LiveSession, LiveStatus
from app.utils.time import utcnow
from tests.conftest import CapturingEmailSender, register
from tests.org_helpers import Actor, Workspace, auth
from tests.test_agent_api import enrol_member


def company_id_of(ws: Workspace) -> str:
    return str(ws.get("/companies/current").json()["id"])


def insert_sessions(
    sync_db: Any, company_id: str, employee_ids: list[str], count: int, *, same_time: bool = False
) -> list[str]:
    """Insert `count` ended sessions spread over the given people. Returns their ids, oldest first."""
    start = utcnow() - timedelta(hours=1)
    documents: list[dict[str, Any]] = []
    ids: list[str] = []
    for i in range(count):
        session = LiveSession(
            company_id=ObjectId(company_id),
            employee_id=ObjectId(employee_ids[i % len(employee_ids)]),
            device_id=ObjectId(),
            viewer_user_id=ObjectId(),
            viewer_name=f"Viewer {i}",
            status=LiveStatus.ENDED,
            expires_at=start + timedelta(hours=1),
            ended_at=start + timedelta(minutes=5),
            end_reason="viewer_stopped",
            duration_seconds=60,
            created_at=start if same_time else start + timedelta(seconds=i),
        )
        documents.append(session.to_document())
        ids.append(str(session.id))
    sync_db["live_sessions"].insert_many(documents)
    return ids


def page(ws: Workspace, token: str | None = None, **params: Any) -> dict[str, Any]:
    response = ws.get("/live/sessions", token=token, **params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def ids_of(body: dict[str, Any]) -> list[str]:
    return [item["id"] for item in body["items"]]


def second_workspace(client: TestClient, mail: CapturingEmailSender) -> Workspace:
    created = register(client, company_name="Paging Rival Co")
    token = str(created["access_token"])
    email = str(created["user"]["email"])  # type: ignore[index]
    listing = client.get("/api/employees", params={"search": email}, headers=auth(token)).json()
    actor = Actor(token, listing["items"][0]["id"], str(created["user"]["id"]), email)  # type: ignore[index]
    return Workspace(client, actor, mail)


def test_first_page_is_the_newest_ten_with_totals(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Pat Paged")["id"]
    ids = insert_sessions(sync_db, company_id_of(ws), [person], 25)

    body = page(ws, page=1, page_size=10)

    assert (body["total"], body["pages"], body["page"], body["page_size"]) == (25, 3, 1, 10)
    assert ids_of(body) == list(reversed(ids))[:10]  # newest first


def test_later_pages_continue_without_gaps_or_repeats(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Pat Paged")["id"]
    ids = insert_sessions(sync_db, company_id_of(ws), [person], 25)
    newest_first = list(reversed(ids))

    assert ids_of(page(ws, page=2, page_size=10)) == newest_first[10:20]
    last = page(ws, page=3, page_size=10)
    assert ids_of(last) == newest_first[20:]  # the final page is partial
    assert (last["total"], last["pages"]) == (25, 3)
    walked = [sid for number in (1, 2, 3) for sid in ids_of(page(ws, page=number, page_size=10))]
    assert walked == newest_first


def test_without_parameters_the_first_page_of_ten_is_returned(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Dee Default")["id"]
    insert_sessions(sync_db, company_id_of(ws), [person], 12)

    body = page(ws)

    assert (body["page"], body["page_size"], body["total"], body["pages"]) == (1, 10, 12, 2)
    assert len(body["items"]) == 10


def test_page_size_is_capped_at_one_hundred_and_page_starts_at_one(ws: Workspace) -> None:
    assert ws.get("/live/sessions", page_size=100).status_code == 200
    invalid: list[dict[str, Any]] = [{"page_size": 101}, {"page_size": 0}, {"page": 0}, {"page": 10_001}]
    for params in invalid:
        response = ws.get("/live/sessions", **params)
        assert response.status_code == 422, params


def test_an_empty_log_is_one_empty_page(ws: Workspace) -> None:
    assert page(ws) == {"items": [], "total": 0, "page": 1, "page_size": 10, "pages": 1}


def test_pages_past_the_end_are_empty_not_errors(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Eli Edge")["id"]
    insert_sessions(sync_db, company_id_of(ws), [person], 25)

    beyond = page(ws, page=4, page_size=10)
    assert beyond["items"] == []
    assert (beyond["total"], beyond["pages"], beyond["page"]) == (25, 3, 4)
    assert page(ws, page=10_000, page_size=100)["items"] == []


def test_employee_filter_pages_and_counts_only_that_person(ws: Workspace, sync_db: Any) -> None:
    company = company_id_of(ws)
    ana = ws.employee("Ana Filter")["id"]
    ben = ws.employee("Ben Filter")["id"]
    ana_ids = insert_sessions(sync_db, company, [ana], 7)
    insert_sessions(sync_db, company, [ben], 9)

    body = page(ws, employee_id=ana, page=1, page_size=5)

    assert (body["total"], body["pages"]) == (7, 2)
    assert ids_of(body) == list(reversed(ana_ids))[:5]
    assert {item["employee"]["id"] for item in body["items"]} == {ana}
    assert ws.get("/live/sessions", employee_id=str(ObjectId())).status_code == 404


def test_totals_follow_the_reporting_line(ws: Workspace, sync_db: Any) -> None:
    company = company_id_of(ws)
    manager = ws.member("Lou Scope", role="MANAGER")
    report, _agent = enrol_member(ws, "Rae Scope", manager_employee_id=manager.employee_id)
    outsider = ws.employee("Ola Scope")["id"]
    insert_sessions(sync_db, company, [report.employee_id], 12)
    insert_sessions(sync_db, company, [outsider], 13)

    body = page(ws, token=manager.token, page=1, page_size=5)

    assert (body["total"], body["pages"]) == (12, 3)  # the 13 sessions on the outsider are not counted
    assert {item["employee"]["id"] for item in body["items"]} == {report.employee_id}
    assert ws.get("/live/sessions", token=manager.token, employee_id=outsider).status_code == 404


def test_other_workspaces_sessions_are_never_counted_or_listed(
    ws: Workspace, client: TestClient, sync_db: Any
) -> None:
    rival = second_workspace(client, ws.mail)
    mine = ws.employee("Mia Mine")["id"]
    theirs = rival.employee("Rita Rival")["id"]
    insert_sessions(sync_db, company_id_of(ws), [mine], 4)
    insert_sessions(sync_db, company_id_of(rival), [theirs], 6)

    ours = page(ws, page=1, page_size=100)
    assert ours["total"] == 4
    assert {item["employee"]["id"] for item in ours["items"]} == {mine}

    rivals = page(rival, page=1, page_size=100)
    assert rivals["total"] == 6
    assert {item["employee"]["id"] for item in rivals["items"]} == {theirs}

    assert ws.get("/live/sessions", employee_id=theirs).status_code == 404


def test_paging_needs_the_same_permission_as_the_log(ws: Workspace, client: TestClient) -> None:
    assert client.get("/api/live/sessions", params={"page": 1}).status_code == 401
    employee = ws.member("Eve Employee")
    assert ws.get("/live/sessions", token=employee.token, page=1).status_code == 403
    manager = ws.member("Max Manager", role="MANAGER")
    assert ws.get("/live/sessions", token=manager.token, page=1).status_code == 200


def test_sessions_sharing_a_timestamp_are_neither_skipped_nor_repeated(ws: Workspace, sync_db: Any) -> None:
    person = ws.employee("Tie Breaker")["id"]
    ids = insert_sessions(sync_db, company_id_of(ws), [person], 12, same_time=True)

    walked = [sid for number in (1, 2, 3) for sid in ids_of(page(ws, page=number, page_size=5))]

    assert walked == list(reversed(ids))
