from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from bson import ObjectId
from pymongo import IndexModel, UpdateOne
from pymongo.errors import BulkWriteError

from app.models.dialync import DialyncCall, DialyncConnection
from app.repositories.base import TenantRepository
from app.utils.time import utcnow

_DUPLICATE_KEY = 11000

#: Fields refreshed from Dialync on every sync. `employee_id` is deliberately not one of them: it is set when a call
#: is first stored (or by `attach_agent` once its agent matches), so a later code change never moves call history.
_SYNCED_FIELDS = (
    "dialync_agent_id",
    "agent_code",
    "agent_name",
    "call_type",
    "outcome",
    "started_at",
    "duration_seconds",
    "has_recording",
    "channel",
    "contact_name",
    "is_group",
    "remote_number_masked",
)


class DialyncConnectionRepository(TenantRepository[DialyncConnection]):
    collection_name = "dialync_connections"
    model = DialyncConnection
    indexes = (
        IndexModel(
            [("company_id", 1)],
            name="uniq_company_dialync_connection",
            unique=True,
        ),
    )

    async def enabled(self) -> list[DialyncConnection]:
        """Explicit cross-tenant lookup for the background worker."""
        return await self._find_many(
            {"enabled": True},
            sort=(("updated_at", 1),),
            limit=1000,
        )


class DialyncCallRepository(TenantRepository[DialyncCall]):
    collection_name = "dialync_calls"
    model = DialyncCall
    indexes = (
        IndexModel(
            [("company_id", 1), ("dialync_call_id", 1)],
            name="uniq_company_dialync_call",
            unique=True,
        ),
        IndexModel(
            [("company_id", 1), ("employee_id", 1), ("started_at", -1)],
            name="company_employee_call_history",
        ),
        IndexModel(
            [("company_id", 1), ("dialync_agent_id", 1)],
            name="company_dialync_agent",
        ),
    )

    async def upsert_many(self, company_id: ObjectId, calls: Sequence[Mapping[str, Any]]) -> None:
        """Insert new calls and refresh known ones; re-sending the same calls never creates duplicates."""
        if not calls:
            return

        now = utcnow()
        operations = []
        for call in calls:
            fields = {key: call[key] for key in _SYNCED_FIELDS if key in call}
            fields["updated_at"] = now
            operations.append(
                UpdateOne(
                    {"company_id": company_id, "dialync_call_id": call["dialync_call_id"]},
                    {
                        "$set": fields,
                        "$setOnInsert": {"employee_id": call.get("employee_id"), "created_at": now},
                    },
                    upsert=True,
                )
            )

        try:
            await self._collection.bulk_write(operations, ordered=False)
        except BulkWriteError as exc:
            # Two writers inserting the same new call at once: one wins, the other hits the unique index. Every
            # call now exists, so running the batch again only updates.
            errors = exc.details.get("writeErrors", [])
            if not errors or any(error.get("code") != _DUPLICATE_KEY for error in errors):
                raise
            await self._collection.bulk_write(operations, ordered=False)

    async def attach_agent(
        self,
        company_id: ObjectId,
        agent_id: str,
        employee_id: ObjectId,
    ) -> int:
        """Give an agent's still-unmatched calls to the employee the agent now matches."""
        result = await self._collection.update_many(
            {
                "company_id": company_id,
                "dialync_agent_id": agent_id,
                "employee_id": None,
            },
            {
                "$set": {
                    "employee_id": employee_id,
                    "updated_at": utcnow(),
                }
            },
        )
        return result.modified_count
