"""Dialync call sync: agents match employees by employee_code (never guessed), each call is stored once, and the calls go
only to the one workspace the server's integration is configured for. The integration is configured in the environment
only (DIALYNC_API_URL, DIALYNC_API_KEY, DIALYNC_COMPANY_ID): the key is never stored, returned or logged, and the
status page is read-only and for admins. Dialync itself is replaced by an in-memory fake of its /integrations API."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.models.dialync import DialyncConnection
from app.repositories.company import CompanyRepository
from app.repositories.dialync import DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.services.dialync.client import DialyncAPIError, DialyncClient
from app.services.dialync.config import configured_for, dialync_config
from app.services.dialync.sync import (
    DIALYNC_TZ,
    AgentMatch,
    DialyncSync,
    call_document,
    mask_number,
    match_agents,
    newly_matched,
)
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
        self.filter_calls = False  # honour date_from / date_to / agent_ids, as Dialync does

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
            calls = self.calls
            if self.filter_calls:
                params = request.url.params
                ids = params["agent_ids"].split(",") if "agent_ids" in params else None
                first, last = date.fromisoformat(params["date_from"]), date.fromisoformat(params["date_to"])
                calls = [
                    c
                    for c in calls
                    if (ids is None or c["agent"]["id"] in ids)
                    and first <= datetime.fromisoformat(c["started_at"]).astimezone(DIALYNC_TZ).date() <= last
                ]
            items = calls[(page - 1) * size : page * size]
            return httpx.Response(200, json={"items": items, "total": len(calls), "page": page, "page_size": size})
        return httpx.Response(404)

    def client(self, base_url: str, api_key: str, timeout: float) -> DialyncClient:
        return DialyncClient(base_url, api_key, timeout, transport=httpx.MockTransport(self.handle))


def _db(client: TestClient) -> Any:
    return client.app.state.mongo.db  # type: ignore[attr-defined]


def _configured(settings: Settings, company_id: ObjectId | None, *, key: str = API_KEY) -> Settings:
    """`settings` with the integration configured in the environment for `company_id` (None: no DIALYNC_COMPANY_ID)."""
    return settings.model_copy(
        update={
            "dialync_api_url": API_URL,
            "dialync_api_key": SecretStr(key),
            "dialync_company_id": str(company_id) if company_id is not None else "",
        }
    )


def configure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, company_id: ObjectId | None, *, key: str = API_KEY
) -> None:
    """Configure the running server's integration (its environment) for `company_id`, for this test only."""
    monkeypatch.setattr(settings, "dialync_api_url", API_URL)
    monkeypatch.setattr(settings, "dialync_api_key", SecretStr(key))
    monkeypatch.setattr(settings, "dialync_company_id", str(company_id) if company_id is not None else "")


def _sync(
    client: TestClient, settings: Settings, fake: FakeDialync, company_id: ObjectId | None, *, key: str = API_KEY
) -> DialyncSync:
    """A sync whose environment configures the integration for `company_id`."""
    db = _db(client)
    return DialyncSync(
        connection_repository=DialyncConnectionRepository(db),
        call_repository=DialyncCallRepository(db),
        employee_repository=EmployeeRepository(db),
        company_repository=CompanyRepository(db),
        settings=_configured(settings, company_id, key=key),
        client_factory=fake.client,
    )


def _sync_state(client: TestClient, company_id: ObjectId) -> DialyncConnection:
    """The workspace's sync state (created on first use, as the first sync does)."""
    state: DialyncConnection = client.portal.call(  # type: ignore[union-attr]
        DialyncConnectionRepository(_db(client)).for_company, company_id
    )
    return state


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


def test_the_integration_needs_url_key_and_workspace_from_the_environment() -> None:
    base = Settings(jwt_secret="x" * 48, _env_file=None)
    company = ObjectId()
    assert dialync_config(base) is None  # nothing set: off

    full = _configured(base, company)
    config = dialync_config(full)
    assert config is not None
    assert (config.api_url, config.api_key.get_secret_value(), config.company_id) == (API_URL, API_KEY, company)
    assert configured_for(full, company) and not configured_for(full, ObjectId())

    # Any one missing (or a company id that isn't one) leaves it off: never "every workspace".
    for missing in (
        {"dialync_api_url": ""},
        {"dialync_api_key": None},
        {"dialync_api_key": SecretStr("   ")},
        {"dialync_company_id": ""},
        {"dialync_company_id": "not-an-id"},
    ):
        partial = full.model_copy(update=missing)
        assert dialync_config(partial) is None, missing
        assert not configured_for(partial, company), missing

    # Dialync trims its key, so a stray newline from the host's env editor still matches.
    padded = dialync_config(full.model_copy(update={"dialync_api_key": SecretStr(f" {API_KEY}\n")}))
    assert padded is not None and padded.api_key.get_secret_value() == API_KEY

    # The key never shows in a repr (logs, tracebacks, error pages).
    assert API_KEY not in repr(full) and API_KEY not in str(full.model_dump())
    assert API_KEY not in repr(config)


def test_the_key_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    company = ObjectId()
    monkeypatch.setenv("DIALYNC_API_URL", API_URL)
    monkeypatch.setenv("DIALYNC_API_KEY", API_KEY)
    monkeypatch.setenv("DIALYNC_COMPANY_ID", str(company))
    settings = Settings(jwt_secret="x" * 48, _env_file=None)
    assert settings.dialync_api_key is not None and settings.dialync_api_key.get_secret_value() == API_KEY
    assert configured_for(settings, company)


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


def test_a_partial_dialync_setup_never_stops_the_server() -> None:
    # Only the address, or a malformed workspace id: the integration stays off, the server still starts.
    for extra in ({"dialync_api_url": API_URL}, {"dialync_api_url": API_URL, "dialync_company_id": "typo"}):
        partial = Settings(**(SAFE_PRODUCTION | extra), _env_file=None)
        assert partial.configuration_problems() == []
        assert dialync_config(partial) is None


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
    sync = _sync(client, settings, fake, company_id)
    connection = _sync_state(client, company_id)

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
    sync = _sync(client, settings, fake, company_id)
    connection = _sync_state(client, company_id)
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


def test_the_calls_go_only_to_the_configured_workspace(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    other = register(client, company_name="Other Calls Co")
    other_token = str(other["access_token"])
    other_company = ObjectId(client.get("/api/companies/current", headers=auth(other_token)).json()["id"])
    other_admin = client.get(
        "/api/employees", params={"search": other["user"]["email"]}, headers=auth(other_token)  # type: ignore[index]
    ).json()["items"][0]["id"]
    mine = _company_id(ws)
    # A sync-state record left from the per-workspace keys of earlier releases: it must not make that workspace sync.
    sync_db["dialync_connections"].insert_one(
        {"_id": ObjectId(), "company_id": other_company, "enabled": True, "matched_agents": [], "unmatched_agents": []}
    )

    # Both admins have the code ADMIN-001: the server's one key still feeds only the configured workspace.
    fake = FakeDialync(agents=[_agent("a1", "ADMIN-001")], calls=[_call("same-id", "a1")])
    sync = _sync(client, settings, fake, mine)
    assert client.portal.call(sync.sync_all) is True  # type: ignore[union-attr]
    ours = sync_db["dialync_calls"].find_one({"company_id": mine, "dialync_call_id": "same-id"})
    assert ours["employee_id"] == ObjectId(ws.admin.employee_id)
    assert sync_db["dialync_calls"].count_documents({"company_id": other_company}) == 0

    # Even asked directly, a sync refuses any workspace but the configured one, and fetches nothing for it.
    fetched = len(fake.requests)
    assert client.portal.call(sync.sync_company, _sync_state(client, other_company)) is False  # type: ignore[union-attr]
    assert len(fake.requests) == fetched
    assert sync_db["dialync_calls"].count_documents({"company_id": other_company}) == 0

    # Configured for the other workspace instead, it gets its own copy (Dialync's call ids are per workspace here).
    moved = _sync(client, settings, fake, other_company)
    assert client.portal.call(moved.sync_all) is True  # type: ignore[union-attr]
    theirs = sync_db["dialync_calls"].find_one({"company_id": other_company, "dialync_call_id": "same-id"})
    assert theirs["_id"] != ours["_id"]
    assert theirs["employee_id"] == ObjectId(other_admin)


def test_sync_all_needs_the_whole_configuration_and_a_real_workspace(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    fake = FakeDialync(agents=[_agent("a1", "ADMIN-001")], calls=[_call("c1", "a1")])
    unconfigured = DialyncSync(
        connection_repository=DialyncConnectionRepository(_db(client)),
        call_repository=DialyncCallRepository(_db(client)),
        employee_repository=EmployeeRepository(_db(client)),
        company_repository=CompanyRepository(_db(client)),
        settings=settings,  # the test server has no Dialync configuration
        client_factory=fake.client,
    )
    assert client.portal.call(unconfigured.sync_all) is False  # type: ignore[union-attr]
    assert client.portal.call(_sync(client, settings, fake, None).sync_all) is False  # type: ignore[union-attr]
    nowhere = ObjectId()  # DIALYNC_COMPANY_ID naming no workspace: nothing is created for it
    assert client.portal.call(_sync(client, settings, fake, nowhere).sync_all) is False  # type: ignore[union-attr]
    assert sync_db["dialync_connections"].count_documents({"company_id": nowhere}) == 0
    assert fake.requests == []

    # Configured: the first run creates the workspace's sync state.
    company_id = _company_id(ws)
    assert client.portal.call(_sync(client, settings, fake, company_id).sync_all) is True  # type: ignore[union-attr]
    saved = sync_db["dialync_connections"].find_one({"company_id": company_id})
    assert saved["last_sync_at"] is not None and saved["last_error"] is None


def test_keys_stored_by_earlier_releases_are_removed(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    elsewhere = ObjectId()
    for company in (company_id, elsewhere):
        sync_db["dialync_connections"].delete_many({"company_id": company})
        sync_db["dialync_connections"].insert_one(
            {
                "_id": ObjectId(),
                "company_id": company,
                "enabled": True,
                "api_key_sealed": "c2VhbGVkLWtleS1ieXRlcw==",
                "api_key_hint": "...cdef",
                "last_sync_at": datetime(2026, 12, 9, 13, 5, tzinfo=UTC),
                "matched_agents": [],
                "unmatched_agents": [],
            }
        )

    # Removed on the worker's first run, configured or not, in every workspace; the sync history stays.
    fake = FakeDialync(agents=[], calls=[])
    assert client.portal.call(_sync(client, settings, fake, None).sync_all) is False  # type: ignore[union-attr]
    for company in (company_id, elsewhere):
        saved = sync_db["dialync_connections"].find_one({"company_id": company})
        assert {"api_key_sealed", "api_key_hint", "enabled"}.isdisjoint(saved), company
        assert saved["last_sync_at"] is not None


def test_sync_failures_are_recorded_as_short_codes(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    fake = FakeDialync(agents=[], calls=[])
    sync = _sync(client, settings, fake, company_id)
    connection = _sync_state(client, company_id)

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

    # DIALYNC_API_KEY doesn't match Dialync's WORKPULSE_INTEGRATION_API_KEY.
    mismatched = _sync(client, settings, fake, company_id, key="dk_live_not-the-right-key")
    assert client.portal.call(mismatched.sync_company, _reload(client, connection)) is False  # type: ignore[union-attr]
    assert last_error() == "unauthorized"

    # A success clears the error.
    assert client.portal.call(sync.sync_company, _reload(client, connection)) is True  # type: ignore[union-attr]
    assert last_error() is None


def test_an_unexpected_failure_is_recorded_without_the_key(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any, caplog: pytest.LogCaptureFixture
) -> None:
    company_id = _company_id(ws)
    fake = FakeDialync(agents=[], calls=[])
    sync = _sync(client, settings, fake, company_id)

    def broken(base_url: str, api_key: str, timeout: float) -> DialyncClient:
        raise RuntimeError(f"unexpected failure talking to {base_url}")

    sync._client_factory = broken
    with caplog.at_level(logging.DEBUG):
        assert client.portal.call(sync.sync_all) is False  # type: ignore[union-attr]
    assert sync_db["dialync_connections"].find_one({"company_id": company_id})["last_error"] == "internal_error"
    assert "Dialync sync failed" in caplog.text
    assert API_KEY not in caplog.text


def test_deleting_an_employee_deletes_their_calls(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    ann = ws.employee("Ann Agent", employee_code="AG-DEL")
    fake = FakeDialync(agents=[_agent("a1", "AG-DEL")], calls=[_call("c1", "a1")])
    client.portal.call(_sync(client, settings, fake, company_id).sync_company, _sync_state(client, company_id))  # type: ignore[union-attr]
    assert sync_db["dialync_calls"].count_documents({"company_id": company_id, "employee_id": ObjectId(ann["id"])}) == 1

    assert ws.post(f"/employees/{ann['id']}/status", {"status": "terminated"}).status_code == 200
    assert ws.delete(f"/employees/{ann['id']}").status_code == 204
    assert sync_db["dialync_calls"].count_documents({"company_id": company_id}) == 0


# --- Status API (read-only) -----------------------------------------------------------------------------------------


def test_the_status_is_read_only_and_for_admins(ws: Workspace) -> None:
    member = ws.member("Eve Employee")
    assert ws.get("/integrations/dialync", token=member.token).status_code == 403
    # The key can no longer be entered or removed through the app.
    assert ws.put("/integrations/dialync", {"api_key": API_KEY}).status_code == 405
    assert ws.delete("/integrations/dialync").status_code == 405
    assert ws.put("/integrations/dialync", {"api_key": API_KEY}, token=member.token).status_code == 405

    status = ws.get("/integrations/dialync").json()
    assert status == {
        "configured": False,  # the test server has no Dialync configuration
        "connected": False,
        "last_sync_at": None,
        "last_error": None,
        "workspace_id": str(_company_id(ws)),
    }


def test_the_status_follows_the_environment_and_the_last_sync(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    company_id = _company_id(ws)
    other = register(client, company_name="Unconfigured Co")
    other_token = str(other["access_token"])

    def status(token: str | None = None) -> dict[str, Any]:
        response = ws.get("/integrations/dialync", token=token)
        assert response.status_code == 200, response.text
        assert API_KEY not in response.text and f"...{API_KEY[-4:]}" not in response.text
        body: dict[str, Any] = response.json()
        return body

    configure(settings, monkeypatch, company_id)
    # Configured, not synced yet.
    assert (status()["configured"], status()["connected"], status()["last_sync_at"]) == (True, False, None)

    # Another workspace on the same server isn't configured, and learns nothing about the one that is.
    theirs = status(other_token)
    assert (theirs["configured"], theirs["connected"], theirs["last_error"]) == (False, False, None)
    assert theirs["workspace_id"] != str(company_id)

    fake = FakeDialync(agents=[], calls=[])
    sync = _sync(client, settings, fake, company_id)
    assert client.portal.call(sync.sync_all) is True  # type: ignore[union-attr]
    synced = status()
    assert (synced["configured"], synced["connected"], synced["last_error"]) == (True, True, None)
    assert synced["last_sync_at"] is not None

    # A failed sync (e.g. a rotated key on one side only): disconnected, with the reason and the last good sync.
    fake.fail_with = 401
    assert client.portal.call(sync.sync_all) is False  # type: ignore[union-attr]
    failed = status()
    assert (failed["configured"], failed["connected"], failed["last_error"]) == (True, False, "unauthorized")
    assert failed["last_sync_at"] == synced["last_sync_at"]

    # Configured for another workspace: this one is no longer configured, and an old error no longer shown.
    configure(settings, monkeypatch, ObjectId())
    moved = status()
    assert (moved["configured"], moved["connected"], moved["last_error"]) == (False, False, None)

    # Nothing about the key is ever stored.
    stored = sync_db["dialync_connections"].find_one({"company_id": company_id})
    assert API_KEY not in str(stored) and "api_key_sealed" not in stored and "api_key_hint" not in stored


# --- The employee code is locked while the employee is linked to a Dialync agent -------------------------------------


def _synced(client: TestClient, ws: Workspace, settings: Settings, monkeypatch: pytest.MonkeyPatch, agents: Any) -> None:
    """Configure the integration for the workspace and run one sync against a fake Dialync."""
    company_id = _company_id(ws)
    configure(settings, monkeypatch, company_id)
    sync = _sync(client, settings, FakeDialync(agents=agents, calls=[]), company_id)
    assert client.portal.call(sync.sync_company, _sync_state(client, company_id)) is True  # type: ignore[union-attr]


def test_a_linked_employees_code_cannot_be_changed(
    client: TestClient, ws: Workspace, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann = ws.employee("Ann Linked", employee_code="LK-001")
    _synced(client, ws, settings, monkeypatch, [_agent("a1", "LK-001")])

    refused = ws.patch(f"/employees/{ann['id']}", {"employee_code": "LK-002"})
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "employee_code_linked_to_dialync"
    assert refused.json()["error"]["message"] == "This employee is linked to Dialync. Their code can't be changed."
    assert ws.get(f"/employees/{ann['id']}").json()["employee_code"] == "LK-001"

    # Saving the same code again (a whole form) still works.
    same = ws.patch(f"/employees/{ann['id']}", {"employee_code": "lk-001", "job_title": "Caller"})
    assert same.status_code == 200, same.text
    assert same.json()["job_title"] == "Caller"


def test_an_employee_who_is_not_linked_can_still_change_their_code(
    client: TestClient, ws: Workspace, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    bob = ws.employee("Bob Unlinked", employee_code="LK-010")
    _synced(client, ws, settings, monkeypatch, [_agent("a1", "SOMEONE-ELSE")])  # no agent has Bob's code

    changed = ws.patch(f"/employees/{bob['id']}", {"employee_code": "LK-011"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["employee_code"] == "LK-011"


def test_an_employee_without_a_code_can_be_given_one(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cy = ws.employee("Cy Older", employee_code="LK-020")
    sync_db["employees"].update_one({"_id": ObjectId(cy["id"])}, {"$set": {"employee_code": None}})  # an older record
    _synced(client, ws, settings, monkeypatch, [_agent("a1", "LK-021")])

    given = ws.patch(f"/employees/{cy['id']}", {"employee_code": "lk-021"})
    assert given.status_code == 200, given.text
    assert given.json()["employee_code"] == "LK-021"


# --- Older calls for an agent matched for the first time -------------------------------------------------------------


def _days_ago(days: int) -> str:
    """A call time (10:30 India time) this many days ago, as Dialync sends it."""
    day = datetime.now(DIALYNC_TZ).date() - timedelta(days=days)
    return datetime(day.year, day.month, day.day, 10, 30, tzinfo=DIALYNC_TZ).isoformat()


def _backfill_requests(fake: FakeDialync) -> int:
    """How many call requests asked for particular agents (only the older-calls fetch does)."""
    return len([r for r in fake.requests if "agent_ids" in r.url.params])


def _agent_matched_late(client: TestClient, ws: Workspace, settings: Settings) -> Any:
    """One sync while nobody matches the agent (it sets the sync time), then the employee gets the code and the agent's
    calls from today, 5 days ago (before the usual 2-day window) and 20 days ago (before the 7-day limit) exist."""
    company_id = _company_id(ws)
    fake = FakeDialync(agents=[_agent("a1", "LATE-001")], calls=[])
    fake.filter_calls = True
    sync = _sync(client, settings, fake, company_id)
    connection = _sync_state(client, company_id)
    assert client.portal.call(sync.sync_company, connection) is True  # type: ignore[union-attr]

    ann = ws.employee("Ann Late", employee_code="LATE-001")
    fake.calls += [_call(name, "a1", started_at=_days_ago(days)) for name, days in (("new", 0), ("old", 5), ("ancient", 20))]
    return company_id, fake, sync, connection, ann


def test_newly_matched_agents_are_those_the_last_sync_did_not_match() -> None:
    ann, bob = ObjectId(), ObjectId()
    match = AgentMatch(employee_ids={"a1": ann, "a2": bob})
    assert newly_matched([], match) == ["a1", "a2"]
    assert newly_matched([{"agent_id": "a1", "employee_id": ann, "employee_code": "AG-001"}], match) == ["a2"]
    assert newly_matched([{"agent_id": "a1"}, {"agent_id": "a2"}], match) == []


def test_a_newly_matched_agent_gets_calls_older_than_the_usual_window(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id, fake, sync, connection, ann = _agent_matched_late(client, ws, settings)
    assert client.portal.call(sync.sync_company, _reload(client, connection)) is True  # type: ignore[union-attr]

    stored = _stored(sync_db, company_id)
    assert set(stored) == {"new", "old"}  # 5 days ago is fetched only for the new match; 20 days is past the limit
    assert {call["employee_id"] for call in stored.values()} == {ObjectId(ann["id"])}
    assert _backfill_requests(fake) == 1


def test_an_already_matched_agent_does_not_get_older_calls(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id = _company_id(ws)
    ws.employee("Ann Early", employee_code="EARLY-001")
    fake = FakeDialync(agents=[_agent("a1", "EARLY-001")], calls=[])
    fake.filter_calls = True
    sync = _sync(client, settings, fake, company_id)
    connection = _sync_state(client, company_id)
    assert client.portal.call(sync.sync_company, connection) is True  # type: ignore[union-attr]  # matches a1

    fake.calls += [_call("new", "a1", started_at=_days_ago(0)), _call("old", "a1", started_at=_days_ago(5))]
    assert client.portal.call(sync.sync_company, _reload(client, connection)) is True  # type: ignore[union-attr]

    assert set(_stored(sync_db, company_id)) == {"new"}  # only the usual window
    assert _backfill_requests(fake) == 0


def test_older_calls_are_stored_once_however_often_the_sync_runs(
    client: TestClient, ws: Workspace, settings: Settings, sync_db: Any
) -> None:
    company_id, fake, sync, connection, _ann = _agent_matched_late(client, ws, settings)
    for _ in range(3):
        assert client.portal.call(sync.sync_company, _reload(client, connection)) is True  # type: ignore[union-attr]

    assert sync_db["dialync_calls"].count_documents({"company_id": company_id}) == 2
    assert set(_stored(sync_db, company_id)) == {"new", "old"}
    assert _backfill_requests(fake) == 1  # fetched when the agent matched, not again
