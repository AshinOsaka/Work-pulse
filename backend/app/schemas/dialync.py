
from datetime import datetime

from pydantic import BaseModel, Field


class DialyncConnectIn(BaseModel):
    api_key: str = Field(min_length=1, max_length=512)


class DialyncConnectionOut(BaseModel):
    connected: bool
    enabled: bool
    api_key_hint: str | None = None
    last_sync_at: datetime | None = None
    last_error: str | None = None
