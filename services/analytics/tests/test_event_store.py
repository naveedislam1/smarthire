"""Raw event store (MongoDB in production, in-memory here) and the timeline API."""

import uuid

import app.consumers as consumers
from app.event_store import InMemoryEventStore, entity_ids, to_document
from httpx import AsyncClient
from smarthire_common.events import APPLICATION_CREATED, APPLICATION_STAGE_CHANGED, EventEnvelope


def test_entity_ids_and_document() -> None:
    data = {"id": "a1", "job_id": "j1", "candidate_id": "c1", "status": "applied", "x": 1}
    assert entity_ids(data) == ["a1", "j1", "c1"]
    env = EventEnvelope(type=APPLICATION_CREATED, data=data)
    doc = to_document(env)
    assert doc["_id"] == str(env.event_id)
    assert doc["entity_ids"] == ["a1", "j1", "c1"]


async def test_timeline_api(
    client: AsyncClient, recruiter_headers, candidate_headers, monkeypatch
) -> None:
    store = InMemoryEventStore()
    monkeypatch.setattr(consumers, "event_store", store)
    app_id, job_id = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"id": app_id, "job_id": job_id, "candidate_id": str(uuid.uuid4())}
    created = EventEnvelope(type=APPLICATION_CREATED, data={**base, "status": "applied"})
    moved = EventEnvelope(type=APPLICATION_STAGE_CHANGED, data={**base, "status": "screening"})
    for env in (created, moved, created):  # a redelivery is stored once
        await store.append(env)

    resp = await client.get(f"/api/v1/analytics/timeline/{job_id}", headers=recruiter_headers)
    assert resp.status_code == 200, resp.text
    assert [e["type"] for e in resp.json()] == [APPLICATION_CREATED, APPLICATION_STAGE_CHANGED]
    counts = await client.get("/api/v1/analytics/events/counts", headers=recruiter_headers)
    assert counts.json() == {APPLICATION_CREATED: 1, APPLICATION_STAGE_CHANGED: 1}
    forbidden = await client.get(f"/api/v1/analytics/timeline/{job_id}", headers=candidate_headers)
    assert forbidden.status_code == 403
