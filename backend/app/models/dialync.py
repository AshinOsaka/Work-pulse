from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.models.base import PyObjectId, TenantModel


class DialyncConnection(TenantModel):
    """A workspace's link to its Dialync account (one per company). The API key is stored encrypted only."""

    enabled: bool = False
    api_key_sealed: str
    api_key_hint: str
    #: When the last complete sync started; the next one re-reads from a few days before it.
    calls_synced_until: datetime | None = None
    last_sync_at: datetime | None = None
    #: Short code of the last sync failure (unauthorized, rate_limited, unavailable, ...), never a response body.
    last_error: str | None = None
    #: Active Dialync agents that matched no employee: {agent_id, name, employee_code, reason}.
    unmatched_agents: list[dict[str, Any]] = Field(default_factory=list)


class DialyncCall(TenantModel):
    """One call copied from Dialync. Unique per (company_id, dialync_call_id)."""

    dialync_call_id: str
    dialync_agent_id: str
    agent_code: str | None = None
    #: Set when the call is first stored (or later, once its agent matches); never moved by a later code change.
    employee_id: PyObjectId | None = None
    agent_name: str | None = None

    call_type: str = "unknown"
    outcome: str = "unknown"
    started_at: datetime | None = None
    duration_seconds: int = 0

    has_recording: bool = False
    channel: str = "phone"
    contact_name: str | None = None
    is_group: bool | None = None
    remote_number_masked: str | None = None
