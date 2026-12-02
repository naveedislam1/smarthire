"""The index consumer keeps the Qdrant collections current from events."""

import uuid

import app.consumers as consumers
from app.vectorstore import COLLECTION_CANDIDATES, COLLECTION_JOBS
from smarthire_common.events import (
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    EventEnvelope,
)


def _ids(client, collection: str) -> set[str]:
    points, _ = client.scroll(collection_name=collection, limit=100)
    return {str(p.id) for p in points}


async def test_job_upserted_indexed(qdrant_client) -> None:
    jid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(jid),
                "status": "ready",
                "title": "Senior Python Engineer",
                "required_skills": ["python", "fastapi"],
                "extracted_keywords": ["backend", "microservices"],
            },
        )
    )
    assert str(jid) in _ids(qdrant_client, COLLECTION_JOBS)
    point = qdrant_client.retrieve(COLLECTION_JOBS, ids=[str(jid)])[0]
    assert point.payload["title"] == "Senior Python Engineer"
    assert point.payload["required_skills"] == ["python", "fastapi"]


async def test_non_ready_job_not_indexed(qdrant_client) -> None:
    jid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(jid),
                "status": "draft",
                "title": "Draft Job",
                "required_skills": ["python"],
                "extracted_keywords": [],
            },
        )
    )
    assert str(jid) not in _ids(qdrant_client, COLLECTION_JOBS)


async def test_ready_then_non_ready_removes_point(qdrant_client) -> None:
    jid = uuid.uuid4()
    ready = EventEnvelope(
        type=JOB_UPSERTED,
        data={
            "id": str(jid),
            "status": "ready",
            "title": "Go Developer",
            "required_skills": ["go"],
            "extracted_keywords": [],
        },
    )
    await consumers.handle_event(ready)
    assert str(jid) in _ids(qdrant_client, COLLECTION_JOBS)

    not_ready = EventEnvelope(
        type=JOB_UPSERTED,
        data={**ready.data, "status": "archived"},
    )
    await consumers.handle_event(not_ready)
    assert str(jid) not in _ids(qdrant_client, COLLECTION_JOBS)


async def test_job_deleted(qdrant_client) -> None:
    jid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": str(jid),
                "status": "ready",
                "title": "Rust Engineer",
                "required_skills": ["rust"],
                "extracted_keywords": [],
            },
        )
    )
    assert str(jid) in _ids(qdrant_client, COLLECTION_JOBS)

    await consumers.handle_event(
        EventEnvelope(type=JOB_DELETED, data={"id": str(jid)})
    )
    assert str(jid) not in _ids(qdrant_client, COLLECTION_JOBS)


async def test_candidate_upserted_indexed(qdrant_client) -> None:
    cid = uuid.uuid4()
    await consumers.handle_event(
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={
                "id": str(cid),
                "headline": "Backend engineer",
                "bio": "Loves distributed systems",
                "skills": ["python", "kafka"],
            },
        )
    )
    assert str(cid) in _ids(qdrant_client, COLLECTION_CANDIDATES)
