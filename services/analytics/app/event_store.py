"""Raw event store in MongoDB: every domain event, as received, queryable by the
entities it mentions.

The relational fact tables answer fixed metrics; this store keeps the full,
schemaless history so new questions ("everything that happened to application
X", "all events for job Y") can be answered without a migration. Documents::

    {_id: <event_id>, type, occurred_at, data, entity_ids: [...], stored_at}

``_id`` is the event id, so storing a redelivered event is a no-op (idempotent).
``entity_ids`` (every ``id`` / ``*_id`` value in the payload) is indexed together
with ``occurred_at`` for timeline queries.

``MONGO_URL`` unset → an in-memory store (tests, or running without MongoDB).
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Protocol

from smarthire_common.events import EventEnvelope
from smarthire_common.logging import get_logger

logger = get_logger(__name__)


def entity_ids(data: dict) -> list[str]:
    """Every id the event is about (``id``, ``job_id``, ``candidate_id`` ...)."""
    ids = [
        str(value)
        for key, value in data.items()
        if (key == "id" or key.endswith("_id")) and isinstance(value, str) and value
    ]
    return list(dict.fromkeys(ids))


def to_document(env: EventEnvelope) -> dict:
    return {
        "_id": str(env.event_id),
        "type": env.type,
        "occurred_at": env.occurred_at,
        "data": env.data,
        "entity_ids": entity_ids(env.data),
        "stored_at": datetime.now(UTC),
    }


def _public(doc: dict) -> dict:
    out = {k: v for k, v in doc.items() if k not in ("_id", "stored_at")}
    out["event_id"] = doc["_id"]
    return out


class EventStore(Protocol):
    async def append(self, env: EventEnvelope) -> None: ...
    async def timeline(self, entity_id: str, *, limit: int) -> list[dict]: ...
    async def counts_by_type(self) -> dict[str, int]: ...


class InMemoryEventStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    async def append(self, env: EventEnvelope) -> None:
        self.docs.setdefault(str(env.event_id), to_document(env))

    async def timeline(self, entity_id: str, *, limit: int) -> list[dict]:
        hits = [d for d in self.docs.values() if entity_id in d["entity_ids"]]
        hits.sort(key=lambda d: d["occurred_at"])
        return [_public(d) for d in hits[:limit]]

    async def counts_by_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for d in self.docs.values():
            counts[d["type"]] = counts.get(d["type"], 0) + 1
        return counts


class MongoEventStore:
    def __init__(self, url: str, database: str = "smarthire_analytics") -> None:
        from pymongo import AsyncMongoClient

        self._client = AsyncMongoClient(url, tz_aware=True)
        self._events = self._client[database]["events"]
        self._indexed = False

    async def _ensure_indexes(self) -> None:
        if not self._indexed:
            await self._events.create_index([("entity_ids", 1), ("occurred_at", 1)])
            await self._events.create_index([("type", 1), ("occurred_at", -1)])
            self._indexed = True

    async def append(self, env: EventEnvelope) -> None:
        from pymongo.errors import DuplicateKeyError

        await self._ensure_indexes()
        with contextlib.suppress(DuplicateKeyError):  # redelivery: already stored
            await self._events.insert_one(to_document(env))

    async def timeline(self, entity_id: str, *, limit: int) -> list[dict]:
        cursor = self._events.find({"entity_ids": entity_id}).sort("occurred_at", 1).limit(limit)
        return [_public(d) async for d in cursor]

    async def counts_by_type(self) -> dict[str, int]:
        pipeline = [{"$group": {"_id": "$type", "n": {"$sum": 1}}}]
        return {row["_id"]: row["n"] async for row in await self._events.aggregate(pipeline)}

    async def close(self) -> None:
        await self._client.close()


def build_event_store(mongo_url: str | None) -> EventStore:
    if mongo_url:
        logger.info("Raw event store: MongoDB")
        return MongoEventStore(mongo_url)
    logger.info("Raw event store: in-memory (MONGO_URL not set)")
    return InMemoryEventStore()
