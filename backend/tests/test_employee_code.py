"""Employee codes: each company's own identifier for a person (e.g. "OSK-ANG-0001"), which other systems such as
Dialync match people by. New codes are trimmed and upper-cased, may only hold 1-32 letters, digits, ".", "_" and
"-", and are unique within a company whatever their case. Employees from before codes were required keep working."""

from __future__ import annotations

import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient

from app.core.config import Settings
from app.services.bootstrap_service import BootstrapService
from tests.conftest import register, unique_email, unique_employee_code
from tests.org_helpers import Workspace, auth

REQUIRED = "This field is required."
NOT_ALLOWED = "Contains characters that are not allowed."
TOO_LONG = "Must be at most 32 characters."


def add(ws: Workspace, code: Any) -> Any:
    return ws.post(
        "/employees", {"full_name": "Cody Coder", "email": unique_email("cody"), "employee_code": code}
    )


def code_error(response: Any) -> str:
    """The message shown for the employee code of a request refused as invalid."""
    assert response.status_code == 422, response.text
    return {d["field"]: d["message"] for d in response.json()["error"]["details"]}["employee_code"]


def error_code(response: Any) -> str:
    return str(response.json()["error"]["code"])


def store_code(sync_db: Any, employee_id: str, code: str | None) -> None:
    """Write a code straight to the database, as older versions left them: none at all, or lower-case."""
    sync_db["employees"].update_one({"_id": ObjectId(employee_id)}, {"$set": {"employee_code": code}})


# --------------------------------------------------------------------------- creating employees


def test_a_valid_code_is_stored_and_returned(ws: Workspace) -> None:
    created = add(ws, "OSK-ANG-0001")
    assert created.status_code == 201, created.text
    assert created.json()["employee_code"] == "OSK-ANG-0001"
    assert ws.get(f"/employees/{created.json()['id']}").json()["employee_code"] == "OSK-ANG-0001"
    found = ws.get("/employees", search="OSK-ANG-0001").json()["items"]
    assert [e["id"] for e in found] == [created.json()["id"]]


@pytest.mark.parametrize(("sent", "stored"), [("osk-ang-0002", "OSK-ANG-0002"), ("Osk-Ang.x_3", "OSK-ANG.X_3")])
def test_lower_case_codes_are_upper_cased(ws: Workspace, sent: str, stored: str) -> None:
    created = add(ws, sent)
    assert created.status_code == 201, created.text
    assert created.json()["employee_code"] == stored


@pytest.mark.parametrize(("sent", "stored"), [("  OSK-ANG-0004 ", "OSK-ANG-0004"), ("\tosk-5\n", "OSK-5")])
def test_surrounding_whitespace_is_trimmed(ws: Workspace, sent: str, stored: str) -> None:
    created = add(ws, sent)
    assert created.status_code == 201, created.text
    assert created.json()["employee_code"] == stored


@pytest.mark.parametrize(
    "code",
    # Inner spaces, punctuation, an accented letter (E acute) and a look-alike dash (en dash).
    ["OSK ANG 0001", "OSK/ANG/0001", "EMP#1", "emp-1!", chr(0xC9) + "MP-1", "EMP" + chr(0x2013) + "1"],
)
def test_codes_with_other_characters_are_refused(ws: Workspace, code: str) -> None:
    assert code_error(add(ws, code)) == NOT_ALLOWED


@pytest.mark.parametrize("code", ["", "   ", "\t"])
def test_blank_codes_are_refused(ws: Workspace, code: str) -> None:
    assert code_error(add(ws, code)) == REQUIRED


def test_a_code_is_required_for_new_employees(ws: Workspace) -> None:
    missing = ws.post("/employees", {"full_name": "Nora Nocode", "email": unique_email("nora")})
    assert code_error(missing) == REQUIRED
    assert add(ws, None).status_code == 422
    assert ws.get("/employees").json()["total"] == 1  # only the founding admin: nothing was created


def test_codes_may_be_up_to_32_characters(ws: Workspace) -> None:
    longest = add(ws, "A" * 32)
    assert longest.status_code == 201, longest.text
    assert longest.json()["employee_code"] == "A" * 32
    assert code_error(add(ws, "B" * 33)) == TOO_LONG
    # Surrounding whitespace is trimmed before the length is checked.
    assert add(ws, f"  {'c' * 32}  ").json()["employee_code"] == "C" * 32


# --------------------------------------------------------------------------- uniqueness


def test_a_code_is_unique_within_a_company_whatever_its_case(ws: Workspace) -> None:
    assert add(ws, "EMP-100").status_code == 201
    for again in ("EMP-100", "emp-100", " Emp-100 "):
        duplicate = add(ws, again)
        assert duplicate.status_code == 409, duplicate.text
        assert duplicate.json()["error"] == {
            "code": "employee_code_taken",
            "message": "Another employee already uses this employee ID.",
            "details": {"field": "employee_code"},
        }


def test_older_lower_case_codes_count_as_taken(ws: Workspace, sync_db: Any) -> None:
    """The unique index compares exactly, so it alone would let "OLD-7" in next to an older "old-7"."""
    older = ws.employee("Olga Older")
    store_code(sync_db, older["id"], "old-7")
    assert error_code(add(ws, "OLD-7")) == "employee_code_taken"
    other = ws.employee("Otto Other")
    moved = ws.patch(f"/employees/{other['id']}", {"employee_code": "Old-7"})
    assert moved.status_code == 409 and error_code(moved) == "employee_code_taken"


def test_the_same_code_can_be_used_by_another_company(ws: Workspace, client: TestClient) -> None:
    assert add(ws, "SHARED-1").status_code == 201
    other_company = register(client, company_name="Other Co")
    reused = client.post(
        "/api/employees",
        json={"full_name": "Sam Same", "email": unique_email("sam"), "employee_code": "shared-1"},
        headers=auth(str(other_company["access_token"])),
    )
    assert reused.status_code == 201, reused.text
    assert reused.json()["employee_code"] == "SHARED-1"


def test_the_same_code_sent_twice_at_once_is_stored_once(
    ws: Workspace, client: TestClient, sync_db: Any
) -> None:
    code = unique_employee_code("RACE")

    def attempt(_: int) -> Any:
        return client.post(
            "/api/employees",
            json={"full_name": "Rae Race", "email": unique_email("rae"), "employee_code": code.lower()},
            headers=auth(ws.admin.token),
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt, range(5)))
    assert Counter(r.status_code for r in results) == {201: 1, 409: 4}
    assert {error_code(r) for r in results if r.status_code == 409} == {"employee_code_taken"}
    assert sync_db["employees"].count_documents({"employee_code": code}) == 1


# --------------------------------------------------------------------------- updating employees


def test_updates_that_leave_out_the_code_keep_it(ws: Workspace) -> None:
    created = add(ws, "KEEP-1").json()
    updated = ws.patch(f"/employees/{created['id']}", {"job_title": "Team Lead", "location": "Pune"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["job_title"] == "Team Lead"
    assert updated.json()["employee_code"] == "KEEP-1"


def test_an_assigned_code_cannot_be_cleared(ws: Workspace) -> None:
    created = add(ws, "STAY-1").json()
    cleared = ws.patch(f"/employees/{created['id']}", {"employee_code": None, "job_title": "Analyst"})
    assert cleared.status_code == 400, cleared.text
    assert cleared.json()["error"]["code"] == "employee_code_required"
    assert cleared.json()["error"]["details"] == {"field": "employee_code"}
    for blank in ("", "   "):
        assert code_error(ws.patch(f"/employees/{created['id']}", {"employee_code": blank})) == REQUIRED
    after = ws.get(f"/employees/{created['id']}").json()
    assert after["employee_code"] == "STAY-1"
    assert after["job_title"] is None  # the refused update changed nothing


def test_a_code_can_be_changed_to_a_free_one(ws: Workspace) -> None:
    employee = add(ws, "OLD-1").json()
    assert add(ws, "TAKEN-1").status_code == 201
    changed = ws.patch(f"/employees/{employee['id']}", {"employee_code": " new-1 "})
    assert changed.status_code == 200, changed.text
    assert changed.json()["employee_code"] == "NEW-1"
    taken = ws.patch(f"/employees/{employee['id']}", {"employee_code": "taken-1"})
    assert taken.status_code == 409 and error_code(taken) == "employee_code_taken"
    assert ws.get(f"/employees/{employee['id']}").json()["employee_code"] == "NEW-1"
    assert add(ws, "OLD-1").status_code == 201  # the old code is free again


def test_re_sending_an_employees_own_code_changes_nothing(ws: Workspace, sync_db: Any) -> None:
    """Saving a whole profile form re-sends the code: that must never alter or block it, even when it was stored in
    lower case before codes were upper-cased, or differs only in case from another older code."""
    employee, namesake = ws.employee("Rae Resend"), ws.employee("Ray Resend")
    store_code(sync_db, employee["id"], "rae-01")
    store_code(sync_db, namesake["id"], "RAE-01")  # allowed by the old, case-sensitive rule
    for sent in ("rae-01", "RAE-01", " Rae-01 "):
        saved = ws.patch(f"/employees/{employee['id']}", {"employee_code": sent, "job_title": "Analyst"})
        assert saved.status_code == 200, saved.text
        assert saved.json()["employee_code"] == "rae-01"
    saved = ws.patch(f"/employees/{namesake['id']}", {"employee_code": "RAE-01", "job_title": "Analyst"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["employee_code"] == "RAE-01"


# --------------------------------------------------------------------------- employees without a code


@pytest.mark.parametrize("stored_as", ["null", "missing"])
def test_employees_without_a_code_keep_working(ws: Workspace, sync_db: Any, stored_as: str) -> None:
    """First admins and other employees created before codes were required have none: they still load, list and
    can be edited (also when the profile form sends the blank code as null), and get a code whenever one is set."""
    older = [ws.employee("Lee Legacy"), ws.employee("Lou Legacy")]
    for employee in older:
        change = {"$set": {"employee_code": None}} if stored_as == "null" else {"$unset": {"employee_code": ""}}
        sync_db["employees"].update_one({"_id": ObjectId(employee["id"])}, change)

    lee = older[0]["id"]
    assert ws.get(f"/employees/{lee}").json()["employee_code"] is None
    listed = ws.get("/employees", search="Legacy").json()["items"]
    assert [e["employee_code"] for e in listed] == [None, None]
    for body in ({"job_title": "Analyst"}, {"job_title": "Senior Analyst", "employee_code": None}):
        edited = ws.patch(f"/employees/{lee}", body)
        assert edited.status_code == 200, edited.text
        assert edited.json()["job_title"] == body["job_title"]
        assert edited.json()["employee_code"] is None
    added = ws.patch(f"/employees/{lee}", {"employee_code": "lee-0001"})
    assert added.status_code == 200, added.text
    assert added.json()["employee_code"] == "LEE-0001"


def test_startup_backfill_still_links_accounts_without_a_code(
    ws: Workspace, sync_db: Any, settings: Settings
) -> None:
    """The start-up migration gives older accounts an employee record without a code; it must keep working."""
    account = sync_db["users"].find_one({"_id": ObjectId(ws.admin.user_id)})
    account.update(_id=ObjectId(), email=unique_email("older"), full_name="Ola Older", employee_id=None)
    sync_db["users"].insert_one(account)

    async def run_bootstrap() -> None:
        client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(settings.mongodb_url)
        try:
            await BootstrapService(client[settings.mongodb_db]).run()
        finally:
            await client.close()

    asyncio.run(run_bootstrap())
    linked = sync_db["users"].find_one({"_id": account["_id"]})["employee_id"]
    assert linked is not None
    profile = ws.get(f"/employees/{linked}")
    assert profile.status_code == 200, profile.text
    assert profile.json()["employee_code"] is None


# --------------------------------------------------------------------------- signing up


def test_signup_requires_the_founding_admins_employee_code(client: TestClient) -> None:
    email = unique_email("founder")
    body = {"company_name": "Founders Co", "full_name": "Fay Founder", "email": email, "password": "Sup3rSecretPass"}
    assert code_error(client.post("/api/auth/register", json=body)) == REQUIRED
    for code, message in (("", REQUIRED), ("  ", REQUIRED), ("FAY 01", NOT_ALLOWED), ("F" * 33, TOO_LONG)):
        assert code_error(client.post("/api/auth/register", json={**body, "employee_code": code})) == message
    # The refused attempts created nothing (the same e-mail can still sign up), and the code is normalised.
    created = register(client, **{**body, "employee_code": "  fay-0001 "})
    me = client.get(
        "/api/employees", params={"search": email}, headers=auth(str(created["access_token"]))
    ).json()["items"]
    assert [e["employee_code"] for e in me] == ["FAY-0001"]
