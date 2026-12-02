"""Jobs service API tests."""

import uuid

from httpx import AsyncClient

Headers = dict[str, str]


async def _create(client: AsyncClient, headers: Headers, **overrides) -> dict:
    payload = {"title": "Backend Engineer", "description": "Build services."}
    payload.update(overrides)
    resp = await client.post("/api/v1/jobs", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_create_starts_draft(client: AsyncClient, recruiter_headers: Headers) -> None:
    job = await _create(client, recruiter_headers)
    assert job["status"] == "draft"
    assert job["recruiter_id"] is not None


async def test_publish_starts_workflow(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    job = await _create(client, recruiter_headers)
    resp = await client.post(
        f"/api/v1/jobs/{job['id']}/publish", headers=recruiter_headers
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "processing"
    assert client.fake_temporal.started == [job["id"]]
    # re-publish while processing → 422
    again = await client.post(
        f"/api/v1/jobs/{job['id']}/publish", headers=recruiter_headers
    )
    assert again.status_code == 422


async def test_authz(
    client: AsyncClient, recruiter_headers: Headers, candidate_headers: Headers
) -> None:
    assert (await client.get("/api/v1/jobs")).status_code == 401
    resp = await client.post(
        "/api/v1/jobs",
        json={"title": "x", "description": "y"},
        headers=candidate_headers,
    )
    assert resp.status_code == 403
    assert (await client.get("/api/v1/jobs", headers=candidate_headers)).status_code == 200


async def test_missing_404(client: AsyncClient, recruiter_headers: Headers) -> None:
    resp = await client.get(f"/api/v1/jobs/{uuid.uuid4()}", headers=recruiter_headers)
    assert resp.status_code == 404


async def test_hiring_stages_are_validated_and_ordered(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    job = await _create(client, recruiter_headers, hiring_stages=["Offer", "screening"])
    assert job["hiring_stages"] == ["screening", "offer"]
    assert (await _create(client, recruiter_headers))["hiring_stages"] == [
        "screening", "interview", "offer",
    ]
    bad = await client.post(
        "/api/v1/jobs",
        json={"title": "x", "description": "y", "hiring_stages": ["coffee chat"]},
        headers=recruiter_headers,
    )
    assert bad.status_code == 422


async def test_eligibility_fields(client: AsyncClient, recruiter_headers: Headers) -> None:
    job = await _create(
        client, recruiter_headers, min_experience_years=3, mandatory_skills=["Python", "python"]
    )
    assert job["min_experience_years"] == 3
    assert job["mandatory_skills"] == ["python"]


async def _make_ready(client: AsyncClient, db_session, job_id: str) -> None:
    from app.enums import JobStatus
    from app.models import Job

    job = await db_session.get(Job, uuid.UUID(job_id))
    job.status = JobStatus.READY
    await db_session.commit()


async def test_editing_a_ready_job_reprocesses_it(
    client: AsyncClient, recruiter_headers: Headers, db_session
) -> None:
    job = await _create(client, recruiter_headers)
    await _make_ready(client, db_session, job["id"])

    # A non-content change does not reprocess.
    resp = await client.patch(
        f"/api/v1/jobs/{job['id']}", json={"location": "Remote"}, headers=recruiter_headers
    )
    assert resp.json()["status"] == "ready"
    assert client.fake_temporal.started == []

    resp = await client.patch(
        f"/api/v1/jobs/{job['id']}",
        json={"description": "Now with Kafka."},
        headers=recruiter_headers,
    )
    assert resp.json()["status"] == "processing"
    assert client.fake_temporal.started == [job["id"]]


async def test_upload_description_file(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    job = await _create(client, recruiter_headers)
    resp = await client.put(
        f"/api/v1/jobs/{job['id']}/description-file",
        files={"file": ("jd.txt", b"Requirements:\nPython and Kafka", "text/plain")},
        headers=recruiter_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["description"] == "Requirements:\nPython and Kafka"

    bad = await client.put(
        f"/api/v1/jobs/{job['id']}/description-file",
        files={"file": ("jd.exe", b"MZ", "application/octet-stream")},
        headers=recruiter_headers,
    )
    assert bad.status_code == 422


async def test_workflow_start_failure_marks_job_failed(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    async def boom(job_id: str) -> None:
        raise ConnectionError("temporal down")

    client.fake_temporal.start = boom
    job = await _create(client, recruiter_headers)
    resp = await client.post(f"/api/v1/jobs/{job['id']}/publish", headers=recruiter_headers)
    assert resp.status_code == 503
    got = await client.get(f"/api/v1/jobs/{job['id']}", headers=recruiter_headers)
    assert got.json()["status"] == "failed"
