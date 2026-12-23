from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.models.base import PyObjectId, TenantModel

# Call types as Dialync sends them (its `type`: the phone's call direction, trimmed and lower-cased). Its `outcome`
# is the type, except "unanswered" for an outgoing call with no talk time. These follow Dialync's own rules.
INBOUND_CALL_TYPE = "incoming"
OUTBOUND_CALL_TYPE = "outgoing"
#: What counts as a missed call in Dialync's reports.
MISSED_CALL_TYPES = ("missed", "rejected")
#: Calls that never have talk time: the duration Dialync stores for them is ring time.
NO_TALK_CALL_TYPES = ("missed", "rejected", "blocked")


def talk_seconds(call_type: str, duration_seconds: int) -> int:
    """A call's talk time: 0 for missed, rejected and blocked calls, otherwise its duration."""
    return 0 if call_type in NO_TALK_CALL_TYPES else max(duration_seconds, 0)


class DialyncConnection(TenantModel):
    """The sync state of the workspace the Dialync integration is configured for (one per company). Holds no
    credentials: the API key comes only from the server's environment (DIALYNC_API_KEY)."""

    #: When the last complete sync started; the next one re-reads from a few days before it.
    calls_synced_until: datetime | None = None
    last_sync_at: datetime | None = None
    #: Short code of the last sync failure (unauthorized, rate_limited, unavailable, ...), never a response body.
    last_error: str | None = None
    #: Active Dialync agents that matched no employee: {agent_id, name, employee_code, reason}.
    unmatched_agents: list[dict[str, Any]] = Field(default_factory=list)
    #: Dialync agents matched to an employee by the last complete sync: {agent_id, employee_id, employee_code}.
    matched_agents: list[dict[str, Any]] = Field(default_factory=list)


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
