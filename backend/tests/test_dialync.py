"""Dialync call sync: agents match employees by employee_code (never guessed), each call is stored once per workspace,
workspaces never see each other's calls, the API key is stored encrypted and never returned, and only admins manage
the connection. Dialync itself is replaced by an in-memory fake of its /integrations API."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.keys import decrypt_dialync_api_key, encrypt_dialync_api_key
from app.models.dialync import DialyncConnection
from app.repositories.dialync import DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.services.dialync import service as dialync_service
from app.services.dialync.client import DialyncAPIError, DialyncClient
from app.services.dialync.sync import DialyncSync, call_document, mask_number, match_agents
from tests.conftest import register
from tests.org_helpers import Workspace, auth
from tests.test_deployment import SAFE_PRODUCTION

API_URL = "https://dialync.test"
API_KEY = "dk_live_0123456789abcdef"


def _agent(agent_id: str, code: str | None, *, active: bool = True) -> dict[str, Any]:
    return {"id": agent_id, "name": f"Agent {agent_id}", "employee_code": code, "is_active": active}


def _call(call_id: str, agent_id: str, **fields: Any) -> dict[str, Any]:
    """A call as Dialync's `IntegrationCallOut` returns it."""
    return {
        "id": call_id,
        "agent": {"id": agent_id, "name": f"Agent {agent_id}", "phone": None},
        "phone": "+919876543210",
        "phone_raw": "09876543210",
        "type": "outgoing",
        "outcome": "outgoing",
        "started_at": "2026-12-07T10:30:00+05:30",
        "duration_sec": 42,
        "has_recording": False,
        "channel": "phone",
        "contact_name": None,
        "is_group": None,
        **fields,
    }


class FakeDialync:
    """Dialync's integration API in memory: X-API-Key auth, agents list, paged calls."""

    def __init__(self, agents: list[dict[str, Any]], calls: list[dict[str, Any]]) -> None:
        self.agents = agents
        self.calls = calls
        self.requests: list[httpx.Request] = []
        self.fail_with: int | None = None
        self.not_json = False  # answers like a web page: DIALYNC_API_URL isn't Dialync's API
        self.unreachable = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        if self.not_json:
            return httpx.Response(200, text="<!doctype html><title>Not Dialync</title>")
        if self.fail_with is not None:
            return httpx.Response(self.fail_with, json={"detail": "error"})
        if request.headers.get("X-API-Key") != API_KEY:
            return httpx.Response(401, json={"detail": "Invalid API key"})
        if request.url.path == "/integrations/agents":
            return httpx.Response(200, json=self.agents)
        if request.url.path == "/integrations/calls":
            page, size = int(request.url.params["page"]), int(request.url.params["page_size"])
            items = self.calls[(page - 1) * size : page * size]
            return httpx.Response(
                200, json={"items": items, "total": len(self.calls), "page": page, "page_size": size}
            )
        return httpx.Response(404)

    def client(self, base_url: str, api_key: str, timeout: float) -> DialyncClient:
        return DialyncClient(base_url, api_key, timeout, transport=httpx.MockTransport(self.handle))


def _db(client: TestClient) -> Any:
    return client.app.state.mongo.db  # type: ignore[attr-defined]


def _sync(client: TestClient, settings: Settings, fake: FakeDialync) -> DialyncSync:
    db = _db(client)
    return DialyncSync(
        connection_repository=DialyncConnectionRepository(db),
        call_repository=DialyncCallRepository(db),
        employee_repository=EmployeeRepository(db),
        settings=settings.model_copy(update={"dialync_api_url": API_URL}),
        client_factory=fake.client,
    )


def _connect(client: TestClient, settings: Settings, company_id: ObjectId) -> DialyncConnection:
    connection = DialyncConnection(
        company_id=company_id,
        enabled=True,
        api_key_sealed=encrypt_dialync_api_key(settings, company_id, API_KEY),
        api_key_hint="...cdef",
    )
    created: DialyncConnection = client.portal.call(  # type: ignore[union-attr]
        DialyncConnectionRepository(_db(client)).create, company_id, connection
    )
    return created


def _reload(client: TestClient, connection: DialyncConnection) -> DialyncConnection:
    repository = DialyncConnectionRepository(_db(client))
    found = client.portal.call(repository.get_by_id, connection.company_id, connection.id)  # type: ignore[union-attr]
    assert found is not None
    return found  # type: ignore[no-any-return]


def _company_id(ws: Workspace) -> ObjectId:
    return ObjectId(ws.get("/companies/current").json()["id"])


def _stored(sync_db: Any, company_id: ObjectId) -> dict[str, dict[str, Any]]:
    return {doc["dialync_call_id"]: doc for doc in sync_db["dialync_calls"].find({"company_id": company_id})}


# --- Matching and mapping (no database) ------------------------------------------------------------------------------


def test_agents_match_by_normalised_code_and_never_guess() -> None:
    ann, bob, legacy_a, legacy_b = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    codes = {"AG-001": [ann], "AG-002": [bob], "LEGACY-7": [legacy_a, legacy_b]}
    match = match_agents(
        [
            _agent("a1", " ag-001 "),
            _agent("a2", "AG-002", active=False),  # former agents keep their history
            _agent("a3", None),
            _agent("a4", "AG 004!"),
            _agent("a5", "AG-999"),
            _agent("a6", "legacy-7"),  # two employees hold it in different case: ambiguous
            _agent("a7", None, active=False),  # inactive and unmatched: nothing for an admin to do
        ],
        codes,
    )
    assert match.employee_ids == {"a1": ann, "a2": bob}
    assert match.codes["a1"] == "AG-001"
    assert {u["agent_id"]: u["reason"] for u in match.unmatched} == {
        "a3": "no_code",
        "a4": "invalid_code",
        "a5": "no_employee",
        "a6": "ambiguous",
    }


def test_calls_are_stored_in_utc_with_the_number_masked() -> None:
    employee = ObjectId()
    match = match_agents([_agent("a1", "AG-001")], {"AG-001": [employee]})
    document = call_document(_call("c1", "a1"), match)
    assert document is not None
    assert document["started_at"] == datetime(2026, 12, 7, 5, 0, tzinfo=UTC)  # 10:30 India time
    assert document["employee_id"] == employee
    assert document["agent_code"] == "AG-001"
    assert document["remote_number_masked"] == "+********3210"
    assert "phone" not in document and "phone_raw" not in document
    assert (document["call_type"], document["outcome"], document["duration_seconds"]) == ("outgoing", "outgoing", 42)
    assert call_document({"id": "c2", "agent": {}}, match) is None
    assert mask_number("12") is None


def test_the_api_key_is_sealed_to_its_workspace() -> None:
    settings = Settings(jwt_secret="x" * 48, _env_file=None)  # type: ignore[call-arg]
    mine, other = ObjectId(), ObjectId()
    sealed = encrypt_dialync_api_key(settings, mine, API_KEY)
    assert API_KEY not in sealed
    assert decrypt_dialync_api_key(settings, mine, sealed) == API_KEY
    with pytest.raises(ValueError):
        decrypt_dialync_api_key(settings, other, sealed)
    with pytest.raises(ValueError):
        decrypt_dialync_api_key(settings, mine, "not-base64!")


def test_the_client_sends_its_key_to_dialyncs_integration_api() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    # DIALYNC_API_URL is Dialync's origin (its API lives at /integrations/*); a trailing slash is harmless.
    client = DialyncClient(f"{API_URL}/", API_KEY, transport=httpx.MockTransport(handle))
    assert asyncio.run(client.list_agents()) == []
    assert str(seen[0].url) == f"{API_URL}/integrations/agents"
    assert seen[0].headers["X-API-Key"] == API_KEY
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (httpx.Response(401, json={"detail": "Invalid or missing API key"}), "unauthorized"),
        (httpx.Response(403, json={"detail": "This API key may not use this endpoint"}), "unauthorized"),
        (httpx.Response(404, json={"detail": "Not Found"}), "not_found"),
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(503, json={"detail": "Integration API is not enabled"}), "unavailable"),
        (httpx.Response(422, json={"detail": "bad request"}), "rejected"),
        (httpx.Response(200, text="<!doctype html><title>Some website</title>"), "invalid_response"),
        (httpx.Response(200, json={"items": []}), "invalid_response"),  # agents must be a list
    ],
)
def test_client_failures_have_short_codes(reply: httpx.Response, code: str) -> None:
    client = DialyncClient(API_URL, API_KEY, transport=httpx.MockTransport(lambda request: reply))
    with pytest.raises(DialyncAPIError) as raised:
        asyncio.run(client.list_agents())
    assert raised.value.code == code
    assert API_KEY not in str(raised.value)


def test_an_unreachable_dialync_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = DialyncClient(API_URL, API_KEY, transport=httpx.MockTransport(refuse))
    with pytest.raises(DialyncAPIError) as raised:
        asyncio.run(client.list_agents())
    assert raised.value.code == "unavailable"


def test_production_needs_an_https_dialync_url() -> None:
    with pytest.raises(ValidationError, match="DIALYNC_API_URL"):
        Settings(**(SAFE_PRODUCTION | {"dialync_api_url": "http://dialync.internal"}), _env_file=None)
    safe = Settings(**(SAFE_PRODUCTION | {"dialync_api_url": API_URL}), _env_file=None)
    assert safe.configuration_problems() == []
    assert Settings(jwt_secret="x" * 48, _env_file=None).dialync_api_url == ""  # type: ignore[call-arg]


# --- Sync against the database ---------------------------------------------------------------------------------------


def test_sync_stores_each_call_once_and_matches_agents(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    ann = ws.employee("Ann Agent", employee_code="AG-001")
    fake = FakeDialync(
        agents=[_agent("a1", "AG-001"), _agent("a2", "AG-404")],
        calls=[_call(f"c{i}", "a1") for i in range(250)] + [_call("x1", "a2")],  # two pages
    )
    sync = _sync(client, settings, fake)
    connection = _connect(client, settings, company_id)

    assert client.portal.call(sync.sync_company, connection) is True  # type: ignore[union-attr]
    stored = _stored(sync_db, company_id)
    assert len(stored) == 251
    assert stored["c0"]["employee_id"] == ObjectId(ann["id"])
    assert stored["x1"]["employee_id"] is None  # AG-404 is nobody here
    assert stored["c0"]["started_at"] == datetime(2026, 12, 7, 5, 0)
    assert stored["c0"]["remote_number_masked"] == "+********3210"
    saved = sync_db["dialync_connections"].find_one({"_id": connection.id})
    assert saved["last_error"] is None and saved["calls_synced_until"] is not None
    assert [(u["agent_id"], u["reason"]) for u in saved["unmatched_agents"]] == [("a2", "no_employee")]
    assert all(request.headers["X-API-Key"] == API_KEY for request in fake.requests)
    pages = [r.url.params["page"] for r in fake.requests if r.url.path == "/integrations/calls"]
    assert pages == ["1", "2"]

    # Syncing again refreshes what changed and never duplicates.
    fake.calls[0] = _call("c0", "a1", outcome="unanswered", duration_sec=0)
    assert client.portal.call(sync.sync_company, _reload(client, connection)) is True  # type: ignore[union-attr]
    stored = _stored(sync_db, company_id)
    assert len(stored) == 251
    assert (stored["c0"]["outcome"], stored["c0"]["duration_seconds"]) == ("unanswered", 0)


def test_late_matches_are_attached_and_matches_never_move(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    fake = FakeDialync(agents=[_agent("a1", "AG-777")], calls=[_call("c1", "a1")])
    sync = _sync(client, settings, fake)
    connection = _connect(client, settings, company_id)
    client.portal.call(sync.sync_company, connection)  # type: ignore[union-attr]
    assert _stored(sync_db, company_id)["c1"]["employee_id"] is None

    ann = ws.employee("Ann Agent", employee_code="ag-777")  # stored as AG-777
    client.portal.call(sync.sync_company, _reload(client, connection))  # type: ignore[union-attr]
    assert _stored(sync_db, company_id)["c1"]["employee_id"] == ObjectId(ann["id"])

    # The agent's code now names someone else: Ann keeps her calls, new calls go to Bob.
    bob = ws.employee("Bob Agent", employee_code="AG-888")
    fake.agents[0]["employee_code"] = "AG-888"
    fake.calls.append(_call("c2", "a1"))
    client.portal.call(sync.sync_company, _reload(client, connection))  # type: ignore[union-attr]
    stored = _stored(sync_db, company_id)
    assert stored["c1"]["employee_id"] == ObjectId(ann["id"])
    assert stored["c2"]["employee_id"] == ObjectId(bob["id"])


def test_workspaces_never_see_each_others_calls(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    other = register(client, company_name="Other Calls Co")
    other_token = str(other["access_token"])
    other_company = ObjectId(client.get("/api/companies/current", headers=auth(other_token)).json()["id"])
    other_admin = client.get(
        "/api/employees", params={"search": other["user"]["email"]}, headers=auth(other_token)  # type: ignore[index]
    ).json()["items"][0]["id"]
    mine = _company_id(ws)

    # Both admins have the code ADMIN-001 and Dialync reuses the same call id: each workspace keeps its own.
    fake = FakeDialync(agents=[_agent("a1", "ADMIN-001")], calls=[_call("same-id", "a1")])
    sync = _sync(client, settings, fake)
    for company in (mine, other_company):
        client.portal.call(sync.sync_company, _connect(client, settings, company))  # type: ignore[union-attr]

    ours = sync_db["dialync_calls"].find_one({"company_id": mine, "dialync_call_id": "same-id"})
    theirs = sync_db["dialync_calls"].find_one({"company_id": other_company, "dialync_call_id": "same-id"})
    assert ours["_id"] != theirs["_id"]
    assert ours["employee_id"] == ObjectId(ws.admin.employee_id)
    assert theirs["employee_id"] == ObjectId(other_admin)


def test_sync_failures_are_recorded_as_short_codes(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    fake = FakeDialync(agents=[], calls=[])
    sync = _sync(client, settings, fake)
    connection = _connect(client, settings, company_id)

    def last_error() -> str | None:
        return sync_db["dialync_connections"].find_one({"_id": connection.id})["last_error"]  # type: ignore[no-any-return]

    fake.fail_with = 401
    assert client.portal.call(sync.sync_company, connection) is False  # type: ignore[union-attr]
    assert last_error() == "unauthorized"
    fake.fail_with = 503
    assert client.portal.call(sync.sync_company, connection) is False  # type: ignore[union-attr]
    assert last_error() == "unavailable"
    fake.fail_with = 404  # e.g. DIALYNC_API_URL with a path
    assert client.portal.call(sync.sync_company, connection) is False  # type: ignore[union-attr]
    assert last_error() == "not_found"
    fake.fail_with, fake.not_json = None, True  # a web page, not Dialync's API: not an internal error
    assert client.portal.call(sync.sync_company, connection) is False  # type: ignore[union-attr]
    assert last_error() == "invalid_response"
    fake.not_json = False

    # A key sealed for another workspace is unusable here.
    repository = DialyncConnectionRepository(_db(client))
    copied = encrypt_dialync_api_key(settings, ObjectId(), API_KEY)
    client.portal.call(repository.set_fields, company_id, connection.id, {"api_key_sealed": copied})  # type: ignore[union-attr]
    assert client.portal.call(sync.sync_company, _reload(client, connection)) is False  # type: ignore[union-attr]
    assert last_error() == "key_unreadable"


def test_deleting_an_employee_deletes_their_calls(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    ann = ws.employee("Ann Agent", employee_code="AG-DEL")
    fake = FakeDialync(agents=[_agent("a1", "AG-DEL")], calls=[_call("c1", "a1")])
    client.portal.call(_sync(client, settings, fake).sync_company, _connect(client, settings, company_id))  # type: ignore[union-attr]
    assert sync_db["dialync_calls"].count_documents({"company_id": company_id, "employee_id": ObjectId(ann["id"])}) == 1

    assert ws.post(f"/employees/{ann['id']}/status", {"status": "terminated"}).status_code == 200
    assert ws.delete(f"/employees/{ann['id']}").status_code == 204
    assert sync_db["dialync_calls"].count_documents({"company_id": company_id}) == 0


# --- Connection API --------------------------------------------------------------------------------------------------


def _serve_dialync(fake: FakeDialync, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the server a Dialync address, answered by `fake`."""
    monkeypatch.setattr(settings, "dialync_api_url", API_URL)
    monkeypatch.setattr(
        dialync_service,
        "DialyncClient",
        lambda **kwargs: DialyncClient(**kwargs, transport=httpx.MockTransport(fake.handle)),
    )


def _error(response: httpx.Response) -> tuple[int, str]:
    assert API_KEY not in response.text
    return response.status_code, response.json()["error"]["code"]


def test_only_admins_manage_the_connection_and_the_key_is_never_returned(
    ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = ws.member("Eve Employee")
    assert ws.get("/integrations/dialync", token=member.token).status_code == 403
    status = ws.get("/integrations/dialync").json()
    assert (status["available"], status["connected"]) == (False, False)  # no DIALYNC_API_URL here
    assert _error(ws.put("/integrations/dialync", {"api_key": API_KEY})) == (400, "dialync_not_configured")

    fake = FakeDialync(agents=[], calls=[])
    _serve_dialync(fake, settings, monkeypatch)
    status = ws.get("/integrations/dialync").json()
    assert (status["available"], status["connected"]) == (True, False)
    assert _error(ws.put("/integrations/dialync", {"api_key": "   "})) == (400, "dialync_key_required")
    assert _error(ws.put("/integrations/dialync", {"api_key": "wrong-key-000000"})) == (400, "dialync_key_rejected")
    assert sync_db["dialync_connections"].count_documents({"company_id": _company_id(ws)}) == 0
    assert ws.put("/integrations/dialync", {"api_key": API_KEY}, token=member.token).status_code == 403

    response = ws.put("/integrations/dialync", {"api_key": f"  {API_KEY} "})
    assert response.status_code == 200, response.text
    assert response.json()["connected"] is True and response.json()["api_key_hint"] == "...cdef"
    assert API_KEY not in response.text
    stored = sync_db["dialync_connections"].find_one({"company_id": _company_id(ws)})
    assert API_KEY not in str(stored)
    assert API_KEY not in ws.get("/integrations/dialync").text

    assert ws.delete("/integrations/dialync").json()["connected"] is False
    assert sync_db["dialync_connections"].count_documents({"company_id": _company_id(ws)}) == 0


def test_connecting_says_why_dialync_could_not_be_used(
    ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDialync(agents=[], calls=[])
    _serve_dialync(fake, settings, monkeypatch)

    def connect() -> tuple[int, str]:
        return _error(ws.put("/integrations/dialync", {"api_key": API_KEY}))

    fake.fail_with = 503  # Dialync down, or no integration key set on Dialync
    assert connect() == (502, "dialync_unavailable")
    fake.fail_with = 404  # DIALYNC_API_URL with a path, or another service
    assert connect() == (502, "dialync_not_found")
    fake.fail_with = 429
    assert connect() == (502, "dialync_rate_limited")
    fake.fail_with, fake.not_json = None, True
    assert connect() == (502, "dialync_invalid_response")
    fake.not_json, fake.unreachable = False, True
    assert connect() == (502, "dialync_unavailable")
    assert sync_db["dialync_connections"].count_documents({"company_id": _company_id(ws)}) == 0

    fake.unreachable = False
    connected = ws.put("/integrations/dialync", {"api_key": API_KEY})
    assert connected.status_code == 200, connected.text
    body = connected.json()
    assert (body["available"], body["connected"], body["enabled"], body["last_error"]) == (True, True, True, None)
