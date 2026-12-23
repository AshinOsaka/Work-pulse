from __future__ import annotations

from typing import Any

from bson import ObjectId

from app.core.config import Settings
from app.repositories.dialync import DialyncConnectionRepository
from app.services.dialync.config import configured_for


class DialyncService:
    """A workspace's read-only Dialync status. The integration is configured in the server's environment only
    (DIALYNC_API_URL, DIALYNC_API_KEY, DIALYNC_COMPANY_ID); nothing here accepts, returns or logs the key."""

    def __init__(
        self,
        repository: DialyncConnectionRepository,
        settings: Settings,
    ):
        self.repository = repository
        self.settings = settings

    async def status(self, company_id: ObjectId) -> dict[str, Any]:
        configured = configured_for(self.settings, company_id)
        connections = await self.repository.find_many(company_id, limit=1)
        connection = connections[0] if connections else None
        last_sync_at = connection.last_sync_at if connection else None
        # A failure recorded while the integration was configured elsewhere, or not at all, says nothing now.
        last_error = connection.last_error if connection and configured else None

        return {
            # The server's Dialync integration is set up for this workspace.
            "configured": configured,
            # Configured, and the last sync succeeded.
            "connected": configured and last_sync_at is not None and last_error is None,
            "last_sync_at": last_sync_at,
            "last_error": last_error,
            # What the operator sets DIALYNC_COMPANY_ID to; shown to this workspace's admins only.
            "workspace_id": str(company_id),
        }
