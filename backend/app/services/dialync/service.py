from __future__ import annotations

from typing import Any

from bson import ObjectId

from app.core.config import Settings
from app.core.exceptions import AppError, BadGatewayError, BadRequestError
from app.core.keys import encrypt_dialync_api_key
from app.models.dialync import DialyncConnection
from app.repositories.dialync import DialyncConnectionRepository
from app.services.dialync.client import DialyncAPIError, DialyncClient

_UPSTREAM_MESSAGES = {
    "not_found": "Dialync's integration API wasn't found at this server's Dialync address (DIALYNC_API_URL).",
    "invalid_response": "This server's Dialync address (DIALYNC_API_URL) doesn't answer like Dialync's API.",
    "rate_limited": "Dialync is limiting requests. Try again in a minute.",
    "rejected": "Dialync refused the request.",
}


def connect_error(exc: DialyncAPIError) -> AppError:
    """Why a key couldn't be checked, precise enough to act on: a key Dialync refuses is the admin's to fix (400);
    anything else is Dialync or this server's setup (502). Never includes Dialync's response or the key."""
    if exc.code == "unauthorized":
        return BadRequestError(
            "Dialync rejected this API key. Use the WorkPulse integration key from Dialync.",
            code="dialync_key_rejected",
        )
    message = _UPSTREAM_MESSAGES.get(
        exc.code, "Couldn't reach Dialync, or its integration API is switched off. Try again later."
    )
    return BadGatewayError(message, code=f"dialync_{exc.code}")


class DialyncService:
    """A workspace's Dialync connection: connect (validate and store the key encrypted), status, disconnect.
    The API key is never returned or logged; only a short hint of its last characters is kept for display."""

    def __init__(
        self,
        repository: DialyncConnectionRepository,
        settings: Settings,
    ):
        self.repository = repository
        self.settings = settings

    async def _current(self, company_id: ObjectId) -> DialyncConnection | None:
        connections = await self.repository.find_many(company_id, limit=1)
        return connections[0] if connections else None

    async def connect(self, company_id: ObjectId, api_key: str) -> DialyncConnection | None:
        api_key = api_key.strip()

        if not api_key:
            raise BadRequestError("Dialync API key is required.", code="dialync_key_required")
        if not self.settings.dialync_api_url:
            raise BadRequestError(
                "The Dialync integration is not configured on this server.", code="dialync_not_configured"
            )

        client = DialyncClient(
            base_url=self.settings.dialync_api_url,
            api_key=api_key,
            timeout=self.settings.dialync_request_timeout_seconds,
        )

        # A wrong key or an unreachable Dialync stores nothing.
        try:
            await client.list_agents()
        except DialyncAPIError as exc:
            raise connect_error(exc) from exc

        data: dict[str, Any] = {
            "enabled": True,
            "api_key_sealed": encrypt_dialync_api_key(self.settings, company_id, api_key),
            # A hint of a short key would be most of the key.
            "api_key_hint": f"...{api_key[-4:]}" if len(api_key) >= 12 else "...",
            "last_error": None,
        }

        existing = await self._current(company_id)
        if existing:
            return await self.repository.update_by_id(company_id, existing.id, data)

        return await self.repository.create(
            company_id,
            DialyncConnection(company_id=company_id, **data),
        )

    async def status(self, company_id: ObjectId) -> dict[str, Any]:
        connection = await self._current(company_id)
        # False: this server has no DIALYNC_API_URL, so nobody can connect and no sync runs.
        available = bool(self.settings.dialync_api_url)

        if connection is None:
            return {
                "available": available,
                "connected": False,
                "enabled": False,
                "api_key_hint": None,
                "last_sync_at": None,
                "last_error": None,
            }

        return {
            "available": available,
            "connected": True,
            "enabled": connection.enabled,
            "api_key_hint": connection.api_key_hint,
            "last_sync_at": connection.last_sync_at,
            "last_error": connection.last_error,
        }

    async def disconnect(self, company_id: ObjectId) -> None:
        connection = await self._current(company_id)

        if connection:
            await self.repository.delete_by_id(company_id, connection.id)
