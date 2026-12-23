
from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel

from app.schemas.common import APIModel


class DialyncConnectionOut(BaseModel):
    """Read-only status of the workspace's Dialync integration. Never includes the API key or any part of it."""

    #: The server's integration (DIALYNC_API_URL, DIALYNC_API_KEY, DIALYNC_COMPANY_ID) is set up for this workspace.
    configured: bool
    #: Configured, and the last sync succeeded.
    connected: bool
    #: When the last successful sync finished.
    last_sync_at: datetime | None = None
    #: Short code of the last sync failure (unauthorized, unavailable, ...); None after a successful sync.
    last_error: str | None = None
    #: This workspace's id: the value of DIALYNC_COMPANY_ID that configures the integration for it.
    workspace_id: str


class DialyncCallOut(APIModel):
    """A synced Dialync call of an employee. The customer's number is masked to its last four digits."""

    id: str
    dialync_call_id: str
    employee_id: str
    employee_name: str | None = None
    agent_name: str | None = None
    #: Dialync's call type: incoming, outgoing, missed, rejected, unknown (or what the phone reported).
    call_type: str
    #: The call type, except "unanswered" for an outgoing call with no talk time.
    outcome: str
    started_at: datetime | None = None
    duration_seconds: int
    #: 0 for missed, rejected and blocked calls (their duration is ring time), otherwise the duration.
    talk_seconds: int
    has_recording: bool
    channel: str
    contact_name: str | None = None
    is_group: bool | None = None
    remote_number_masked: str | None = None


class DialyncCallDayOut(APIModel):
    employee_id: str
    employee_name: str | None = None
    day: date
    call_count: int
    talk_seconds: int
    inbound_count: int
    outbound_count: int
    missed_count: int


class DialyncCallSummaryOut(APIModel):
    date_from: date
    date_to: date
    #: The workspace timezone the days are cut in.
    timezone: str
    #: One row per employee and day that had calls; newest day first.
    rows: list[DialyncCallDayOut]


class DialyncEmployeeState(StrEnum):
    NO_CODE = "no_code"
    CONNECTED = "connected"
    NOT_CONNECTED = "not_connected"


class DialyncEmployeeStateOut(APIModel):
    employee_id: str
    #: no_code: the employee has no employee code. connected: the workspace's Dialync integration is on and the
    #: last sync matched a Dialync agent to this employee by their current code. not_connected: otherwise.
    state: DialyncEmployeeState
    last_sync_at: datetime | None = None
