"""The Dialync integration's server configuration: DIALYNC_API_URL, DIALYNC_API_KEY and DIALYNC_COMPANY_ID.

Only the operator configures the integration, in the server's environment: no workspace can enter, see or change the
key. One key reads one Dialync account, so the integration belongs to exactly one workspace (DIALYNC_COMPANY_ID);
every other workspace stays unconnected. Without all three values the integration is off.
"""

from __future__ import annotations

from dataclasses import dataclass

from bson import ObjectId
from pydantic import SecretStr

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class DialyncConfig:
    api_url: str
    #: Stays a SecretStr until the request is built, so it never shows in a repr, log line or traceback.
    api_key: SecretStr
    company_id: ObjectId


def dialync_config(settings: Settings) -> DialyncConfig | None:
    """The integration's configuration if it is complete, else None (the integration is off)."""
    api_url = settings.dialync_api_url.strip()
    # Dialync trims its WORKPULSE_INTEGRATION_API_KEY the same way, so a stray newline in either env var is harmless.
    api_key = settings.dialync_api_key.get_secret_value().strip() if settings.dialync_api_key is not None else ""
    company = settings.dialync_company_id.strip()
    if not api_url or not api_key or not ObjectId.is_valid(company):
        return None
    return DialyncConfig(api_url=api_url, api_key=SecretStr(api_key), company_id=ObjectId(company))


def configured_for(settings: Settings, company_id: ObjectId) -> bool:
    """Whether this workspace is the one the server's Dialync integration is configured for."""
    config = dialync_config(settings)
    return config is not None and config.company_id == company_id
