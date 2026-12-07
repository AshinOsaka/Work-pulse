from __future__ import annotations

from typing import Any

from bson import ObjectId

from app.core.config import Settings
from app.core.keys import encrypt_dialync_api_key
from app.models.dialync import DialyncConnection
from app.repositories.dialync import DialyncConnectionRepository
from app.services.dialync.client import DialyncClient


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
            raise ValueError("Dialync API key is required.")
        if not self.settings.dialync_api_url:
            raise ValueError("The Dialync integration is not configured on this server.")

        client = DialyncClient(
            base_url=self.settings.dialync_api_url,
            api_key=api_key,
            timeout=self.settings.dialync_request_timeout_seconds,
        )

        # Raises DialyncAPIError for a wrong key or an unreachable Dialync: nothing is stored then.
        await client.list_agents()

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

        if connection is None:
            return {
                "connected": False,
                "enabled": False,
                "api_key_hint": None,
                "last_sync_at": None,
                "last_error": None,
            }

        return {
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
