"""Assistant API: authz, sync answers, SSE streaming, async tasks, usage events."""

import json
import uuid

from app.llm import OfflineProvider
from app.models import AssistantInteraction, AssistantTask
from app.service import AssistantService
from app.worker import TaskWorker
from httpx import AsyncClient
from smarthire_common.events import ASSISTANT_QUERY, TOPIC_ASSISTANT, OutboxEvent
from sqlalchemy import select

from tests.conftest import FakeRetriever, auth, seed_candidate, seed_job

BASE = "/api/v1/assistant"


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


async def _events(factory) -> list[OutboxEvent]:
    async with factory() as s:
        return list((await s.scalars(select(OutboxEvent))).all())


# --- auth / authz ---


async def test_requires_token(client: AsyncClient) -> None:
    resp = await client.post(f"{BASE}/candidate/fit", json={"job_id": str(uuid.uuid4())})
    assert resp.status_code == 401


async def test_candidate_cannot_use_recruiter_endpoints(client: AsyncClient) -> None:
    resp = await client.post(
        f"{BASE}/recruiter/resume-summary",
        json={"candidate_id": str(uuid.uuid4())},
        headers=auth("candidate", uuid.uuid4()),
    )
    assert resp.status_code == 403


async def test_recruiter_cannot_use_candidate_endpoints(client, recruiter_headers) -> None:
    resp = await client.post(
        f"{BASE}/candidate/fit", json={"job_id": str(uuid.uuid4())}, headers=recruiter_headers
    )
    assert resp.status_code == 403


async def test_recruiter_cannot_use_assistant_on_another_recruiters_job(
    client, factory, recruiter_headers
) -> None:
    job = await seed_job(factory, recruiter_id=uuid.uuid4())
    resp = await client.post(
        f"{BASE}/recruiter/job-description?mode=sync",
        json={"job_id": str(job.id)},
        headers=recruiter_headers,
    )
    assert resp.status_code == 403


async def test_candidate_fit_answers_about_own_profile_only(client, factory) -> None:
    job = await seed_job(factory)
    me = await seed_candidate(factory, skills=["Python", "FastAPI", "PostgreSQL"])
    other = await seed_candidate(factory, email="x@example.com", skills=[])
    resp = await client.post(
        f"{BASE}/candidate/fit",
        # Extra fields (e.g. someone else's candidate_id) are ignored.
        json={"job_id": str(job.id), "candidate_id": str(other.id)},
        headers=auth("candidate", me.id),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"]["candidate"]["id"] == str(me.id)
    assert "resume_text" not in body["data"]["candidate"]  # stripped from responses
    assert body["answer"].startswith("**Fit: strong.**")


async def test_candidate_gets_404_for_unpublished_job(client, factory) -> None:
    job = await seed_job(factory, status="draft")
    resp = await client.post(
        f"{BASE}/candidate/improve", json={"job_id": str(job.id)},
        headers=auth("candidate", uuid.uuid4()),
    )
    assert resp.status_code == 404


async def test_validation_error(client, recruiter_headers) -> None:
    resp = await client.post(
        f"{BASE}/recruiter/shortlist?mode=sync",
        json={"job_id": str(uuid.uuid4()), "top_k": 500},
        headers=recruiter_headers,
    )
    assert resp.status_code == 422


# --- sync ---


async def test_resume_summary_sync_records_interaction_and_usage_event(
    client, factory, recruiter_id, recruiter_headers
) -> None:
    cand = await seed_candidate(factory)
    resp = await client.post(
        f"{BASE}/recruiter/resume-summary", json={"candidate_id": str(cand.id)},
        headers=recruiter_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "resume_summary"
    assert "Ada Lovelace" in body["answer"]
    assert body["usage"]["output_tokens"] > 0

    async with factory() as s:
        interaction = await s.get(AssistantInteraction, uuid.UUID(body["interaction_id"]))
    assert interaction.status == "succeeded" and interaction.mode == "sync"
    events = await _events(factory)
    assert len(events) == 1
    ev = events[0]
    assert ev.topic == TOPIC_ASSISTANT and ev.type == ASSISTANT_QUERY
    data = ev.payload["data"]
    assert data["kind"] == "resume_summary"
    assert data["role"] == "recruiter"
    assert data["user_id"] == str(recruiter_id)
    assert data["candidate_id"] == str(cand.id)
    assert data["status"] == "succeeded"
    assert data["output_tokens"] == body["usage"]["output_tokens"]


async def test_failed_run_is_recorded(client, factory, recruiter_headers) -> None:
    cand = await seed_candidate(factory)

    from app.dependencies import get_provider_dep
    from app.errors import LLMUnavailableError

    class DownProvider:
        name = "down"

        async def generate(self, request, on_delta=None):
            raise LLMUnavailableError()

    client._transport.app.dependency_overrides[get_provider_dep] = lambda: DownProvider()
    resp = await client.post(
        f"{BASE}/recruiter/resume-summary", json={"candidate_id": str(cand.id)},
        headers=recruiter_headers,
    )
    assert resp.status_code == 503
    events = await _events(factory)
    assert [e.payload["data"]["status"] for e in events] == ["failed"]


# --- streaming ---


async def test_ranking_explanation_streams_sse(client, factory, recruiter_headers) -> None:
    job = await seed_job(factory)
    cand = await seed_candidate(factory)
    resp = await client.post(
        f"{BASE}/recruiter/ranking-explanation?stream=true",
        json={"job_id": str(job.id), "candidate_id": str(cand.id)},
        headers=recruiter_headers,
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    assert events[0][0] == "start"
    deltas = [d["text"] for e, d in events if e == "delta"]
    assert len(deltas) > 3
    final = events[-1]
    assert final[0] == "final"
    assert "".join(deltas) == final[1]["answer"]
    assert len(await _events(factory)) == 1


async def test_stream_precheck_errors_are_plain_http(client, recruiter_headers) -> None:
    resp = await client.post(
        f"{BASE}/recruiter/resume-summary?stream=true",
        json={"candidate_id": str(uuid.uuid4())},
        headers=recruiter_headers,
    )
    assert resp.status_code == 404


# --- async tasks ---


async def test_shortlist_defaults_to_async_task_lifecycle(
    client, factory, retriever, recruiter_id, recruiter_headers
) -> None:
    job = await seed_job(factory, recruiter_id=recruiter_id)
    cand = await seed_candidate(factory, skills=["Python", "FastAPI", "PostgreSQL"])
    retriever.hits = {str(cand.id): 0.8}

    resp = await client.post(
        f"{BASE}/recruiter/shortlist", json={"job_id": str(job.id), "top_k": 3},
        headers=recruiter_headers,
    )
    assert resp.status_code == 202, resp.text
    task = resp.json()
    assert task["status"] == "pending" and task["kind"] == "shortlist"
    assert await _events(factory) == []  # nothing ran on the request path

    # The background worker claims and executes it.
    service = AssistantService(factory, OfflineProvider(), retriever)
    worker = TaskWorker(service, factory)
    assert await worker.run_once() is True
    assert await worker.run_once() is False

    got = await client.get(f"{BASE}/tasks/{task['id']}", headers=recruiter_headers)
    assert got.status_code == 200
    done = got.json()
    assert done["status"] == "succeeded" and done["attempts"] == 1
    assert done["result"]["data"]["ranked"][0]["candidate_id"] == str(cand.id)
    assert done["finished_at"] is not None

    events = await _events(factory)
    assert len(events) == 1 and events[0].payload["data"]["kind"] == "shortlist"
    async with factory() as s:
        inter = (await s.scalars(select(AssistantInteraction))).one()
    assert inter.task_id == uuid.UUID(task["id"]) and inter.mode == "async"
    assert done["result"]["interaction_id"] == str(inter.id)

    listing = await client.get(f"{BASE}/tasks", headers=recruiter_headers)
    assert listing.json()["total"] == 1


async def test_task_is_owner_only(client, factory, recruiter_headers) -> None:
    job = await seed_job(factory)
    resp = await client.post(
        f"{BASE}/recruiter/job-description?mode=async", json={"job_id": str(job.id)},
        headers=recruiter_headers,
    )
    task_id = resp.json()["id"]
    other = await client.get(f"{BASE}/tasks/{task_id}", headers=auth("recruiter", uuid.uuid4()))
    assert other.status_code == 404


async def test_generic_task_submit_checks_role(client, factory) -> None:
    job = await seed_job(factory)
    me = await seed_candidate(factory)
    bad = await client.post(
        f"{BASE}/tasks", json={"kind": "shortlist", "input": {"job_id": str(job.id)}},
        headers=auth("candidate", me.id),
    )
    assert bad.status_code == 403
    ok = await client.post(
        f"{BASE}/tasks", json={"kind": "candidate_fit", "input": {"job_id": str(job.id)}},
        headers=auth("candidate", me.id),
    )
    assert ok.status_code == 202
    unknown = await client.post(
        f"{BASE}/tasks", json={"kind": "nope", "input": {}}, headers=auth("candidate", me.id)
    )
    assert unknown.status_code == 422


async def test_failed_task_and_stale_requeue(factory) -> None:
    from datetime import UTC, datetime, timedelta

    owner = uuid.uuid4()
    async with factory() as s:
        missing_job = AssistantTask(id=uuid.uuid4(), kind="job_description", status="pending",
                                    input={"job_id": str(uuid.uuid4())}, owner_id=owner,
                                    owner_role="recruiter", attempts=0)
        stale = AssistantTask(id=uuid.uuid4(), kind="job_description", status="running",
                              input={"job_id": str(uuid.uuid4())}, owner_id=owner,
                              owner_role="recruiter", attempts=1,
                              started_at=datetime.now(UTC) - timedelta(hours=1))
        s.add_all([missing_job, stale])
        await s.commit()

    worker = TaskWorker(AssistantService(factory, OfflineProvider(), FakeRetriever()), factory,
                        lease_seconds=60)
    assert await worker.requeue_stale() == 1  # the abandoned "running" task
    assert await worker.run_once() and await worker.run_once()

    async with factory() as s:
        tasks = (await s.scalars(select(AssistantTask))).all()
    assert {t.status for t in tasks} == {"failed"}
    assert all("not found" in t.error for t in tasks)
    events = await _events(factory)
    assert [e.payload["data"]["status"] for e in events] == ["failed", "failed"]
