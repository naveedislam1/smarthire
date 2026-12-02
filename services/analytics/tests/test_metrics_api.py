"""Analytics API: GET /analytics/metrics is recruiter-only."""

from httpx import AsyncClient

Headers = dict[str, str]


async def test_metrics_ok_for_recruiter(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    resp = await client.get("/api/v1/analytics/metrics", headers=recruiter_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Fresh DB -> everything zero/empty, but the full shape must be present.
    assert body["total_candidates"] == 0
    assert body["total_recruiters"] == 0
    assert body["total_jobs_published"] == 0
    assert body["new_applications_over_time"] == []
    assert body["application_to_interview_rate"] == 0.0
    assert body["average_time_to_hire_seconds"] is None
    assert body["most_applied_jobs"] == []
    assert body["average_applications_per_candidate"] == 0.0
    assert body["failed_workflows"] == 0


async def test_metrics_forbidden_for_candidate(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    resp = await client.get("/api/v1/analytics/metrics", headers=candidate_headers)
    assert resp.status_code == 403, resp.text


async def test_metrics_unauthorized_without_token(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/analytics/metrics")
    assert resp.status_code == 401, resp.text
