"""Search API tests — ranking, auth, and role enforcement.

Jobs/candidates are ingested through the consumer's ``handle_event`` (the real
indexing path) against the in-memory Qdrant, then queried over HTTP.
"""

import uuid

import app.consumers as consumers
import pytest
from httpx import AsyncClient
from smarthire_common.events import (
    CANDIDATE_UPSERTED,
    JOB_UPSERTED,
    EventEnvelope,
)

Headers = dict[str, str]


async def _ingest_job(title: str, skills: list[str], keywords: list[str]) -> str:
    jid = str(uuid.uuid4())
    await consumers.handle_event(
        EventEnvelope(
            type=JOB_UPSERTED,
            data={
                "id": jid,
                "status": "ready",
                "title": title,
                "required_skills": skills,
                "extracted_keywords": keywords,
            },
        )
    )
    return jid


async def _ingest_candidate(headline: str, skills: list[str]) -> str:
    cid = str(uuid.uuid4())
    await consumers.handle_event(
        EventEnvelope(
            type=CANDIDATE_UPSERTED,
            data={"id": cid, "headline": headline, "bio": "", "skills": skills},
        )
    )
    return cid


async def test_search_jobs_ranks_most_relevant_first(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    job_a = await _ingest_job("python backend developer", ["python", "backend"], [])
    await _ingest_job("java frontend designer", ["java", "frontend"], [])

    resp = await client.get(
        "/api/v1/search/jobs",
        params={"q": "python backend", "limit": 10},
        headers=candidate_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    results = body["results"]
    assert len(results) == 2
    # The job sharing more words with the query ranks first.
    assert results[0]["id"] == job_a
    assert results[0]["score"] >= results[1]["score"]


async def test_search_jobs_requires_token(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/search/jobs", params={"q": "python"})
    assert resp.status_code == 401


async def test_search_jobs_empty_query_rejected(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    resp = await client.get("/api/v1/search/jobs", params={"q": "   "}, headers=candidate_headers)
    assert resp.status_code in (400, 422)

    resp = await client.get("/api/v1/search/jobs", headers=candidate_headers)
    assert resp.status_code in (400, 422)


async def test_search_candidates_forbidden_for_candidate(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    resp = await client.get(
        "/api/v1/search/candidates",
        params={"q": "python"},
        headers=candidate_headers,
    )
    assert resp.status_code == 403


async def test_search_candidates_ok_for_recruiter(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    cand = await _ingest_candidate("python backend engineer", ["python", "kafka"])
    await _ingest_candidate("graphic designer", ["figma", "ui"])

    resp = await client.get(
        "/api/v1/search/candidates",
        params={"q": "python backend"},
        headers=recruiter_headers,
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    assert len(results) == 2
    assert results[0]["id"] == cand


@pytest.mark.parametrize("path", ["/api/v1/search/candidates"])
async def test_search_candidates_requires_token(client: AsyncClient, path: str) -> None:
    resp = await client.get(path, params={"q": "python"})
    assert resp.status_code == 401


async def test_vector_db_outage_is_a_503_not_a_500(
    client: AsyncClient, candidate_headers: Headers, monkeypatch
) -> None:
    """Qdrant down → clear 503 (retryable), never an unhandled 500."""

    class Broken:
        def query_points(self, **_):
            raise ConnectionError("qdrant unreachable")

    from app.dependencies import get_client_dep

    client._transport.app.dependency_overrides[get_client_dep] = lambda: Broken()
    resp = await client.get(
        "/api/v1/search/jobs", params={"q": "python"}, headers=candidate_headers
    )
    assert resp.status_code == 503, resp.text
