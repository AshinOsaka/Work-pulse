from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bson import ObjectId
from pymongo import DESCENDING, IndexModel, UpdateOne
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.models.dialync import (
    INBOUND_CALL_TYPE,
    MISSED_CALL_TYPES,
    NO_TALK_CALL_TYPES,
    OUTBOUND_CALL_TYPE,
    DialyncCall,
    DialyncConnection,
)
from app.repositories.base import Document, TenantRepository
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


@dataclass(frozen=True, slots=True)
class DialyncCallFilter:
    """Which stored calls a read covers. Only calls matched to an employee are ever read: a call whose agent
    matched nobody (`employee_id` null) belongs to no one a viewer may see."""

    #: The employees whose calls to read; None means every matched call in the workspace.
    employee_ids: Sequence[ObjectId] | None
    start: datetime | None = None  # inclusive
    end: datetime | None = None  # exclusive
    call_type: str | None = None
    outcome: str | None = None

    def to_query(self) -> Document:
        if self.employee_ids is None:
            query: Document = {"employee_id": {"$ne": None}}
        else:
            query = {"employee_id": {"$in": [i for i in self.employee_ids if i is not None]}}
        started: Document = {}
        if self.start is not None:
            started["$gte"] = self.start
        if self.end is not None:
            started["$lt"] = self.end
        if started:
            query["started_at"] = started
        if self.call_type is not None:
            query["call_type"] = self.call_type
        if self.outcome is not None:
            query["outcome"] = self.outcome
        return query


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

    async def for_company(self, company_id: ObjectId) -> DialyncConnection:
        """The workspace's sync state, created on its first sync."""
        found = await self.find_many(company_id, limit=1)
        if found:
            return found[0]
        try:
            return await self.create(company_id, DialyncConnection(company_id=company_id))
        except DuplicateKeyError:  # created meanwhile by another process
            found = await self.find_many(company_id, limit=1)
            return found[0]

    async def remove_stored_keys(self) -> int:
        """Delete the API keys (sealed key and hint) that releases before environment-based configuration stored per
        workspace. Cross-tenant on purpose, for the background worker. Returns how many records had one."""
        result = await self._collection.update_many(
            {"$or": [{"api_key_sealed": {"$exists": True}}, {"api_key_hint": {"$exists": True}}]},
            {"$unset": {"api_key_sealed": "", "api_key_hint": "", "enabled": ""}},
        )
        return result.modified_count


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
        # Call pages are newest first with an `_id` tie-break. These two indexes hold that whole order, so a page is
        # read straight off an index instead of sorting every matching call: the workspace-wide list (admins) and
        # one or more employees' calls (everyone else; several employees are merged in order).
        IndexModel(
            [("company_id", 1), ("started_at", -1), ("_id", -1)],
            name="company_call_recent",
        ),
        IndexModel(
            [("company_id", 1), ("employee_id", 1), ("started_at", -1), ("_id", -1)],
            name="company_employee_call_page",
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

    async def page(self, company_id: ObjectId, flt: DialyncCallFilter, *, skip: int, limit: int) -> list[DialyncCall]:
        """One page of matched calls, newest first. The `_id` tie-break keeps the order stable across pages when
        calls share a start time."""
        return await self._find_many(
            self._scoped(company_id, flt.to_query()),
            sort=[("started_at", DESCENDING), ("_id", DESCENDING)],
            skip=skip,
            limit=limit,
        )

    async def count_matching(self, company_id: ObjectId, flt: DialyncCallFilter) -> int:
        """How many calls `page` pages through."""
        return await self.count(company_id, flt.to_query())

    async def daily_totals(self, company_id: ObjectId, flt: DialyncCallFilter, timezone: str) -> list[Document]:
        """Per employee and local day (in `timezone`): call count, talk time and inbound / outbound / missed
        counts. Talk time leaves out the ring time stored on missed, rejected and blocked calls."""
        pipeline: list[Document] = [
            {"$match": self._scoped(company_id, flt.to_query())},
            {
                "$group": {
                    "_id": {
                        "employee_id": "$employee_id",
                        "day": {
                            "$dateToString": {"format": "%Y-%m-%d", "date": "$started_at", "timezone": timezone}
                        },
                    },
                    "call_count": {"$sum": 1},
                    "talk_seconds": {
                        "$sum": {
                            "$cond": [
                                {"$in": ["$call_type", list(NO_TALK_CALL_TYPES)]},
                                0,
                                {"$max": [{"$ifNull": ["$duration_seconds", 0]}, 0]},
                            ]
                        }
                    },
                    "inbound_count": {"$sum": {"$cond": [{"$eq": ["$call_type", INBOUND_CALL_TYPE]}, 1, 0]}},
                    "outbound_count": {"$sum": {"$cond": [{"$eq": ["$call_type", OUTBOUND_CALL_TYPE]}, 1, 0]}},
                    "missed_count": {
                        "$sum": {"$cond": [{"$in": ["$call_type", list(MISSED_CALL_TYPES)]}, 1, 0]}
                    },
                }
            },
        ]
        cursor = await self._collection.aggregate(pipeline)
        return [document async for document in cursor]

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
