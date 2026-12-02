"""Job-specific pipeline, eligibility rules, decisions, notes and interviews."""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import seed_candidate, seed_job

Headers = dict[str, str]


async def _apply(client: AsyncClient, job: uuid.UUID, cand: uuid.UUID, headers: Headers):
    return await client.post(
        "/api/v1/applications",
        json={"job_id": str(job), "candidate_id": str(cand)},
        headers=headers,
    )


async def _move(client, app_id, status, headers, note=None):
    body = {"status": status} if note is None else {"status": status, "note": note}
    return await client.patch(f"/api/v1/applications/{app_id}/stage", json=body, headers=headers)


async def test_mandatory_skills_and_min_experience(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, headers = candidate_user
    await seed_candidate(db_session, cand, skills=["Python"], experience_years=2)

    needs_kafka = await seed_job(db_session, mandatory_skills=["python", "kafka"])
    resp = await _apply(client, needs_kafka, cand, headers)
    assert resp.status_code == 422
    assert "kafka" in resp.json()["detail"]

    senior = await seed_job(db_session, min_experience_years=5)
    resp = await _apply(client, senior, cand, headers)
    assert resp.status_code == 422
    assert "5 years" in resp.json()["detail"]

    fits = await seed_job(db_session, mandatory_skills=["python"], min_experience_years=2)
    assert (await _apply(client, fits, cand, headers)).status_code == 201


async def test_pipeline_follows_the_jobs_stages(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    job = await seed_job(db_session, hiring_stages=["interview"])  # no screening/offer
    app_id = (await _apply(client, job, cand, headers)).json()["id"]

    skip = await _move(client, app_id, "screening", recruiter_headers)
    assert skip.status_code == 422
    assert "allowed next" in skip.json()["detail"]
    assert (await _move(client, app_id, "interview", recruiter_headers)).status_code == 200

    hired = await _move(client, app_id, "hired", recruiter_headers, note="Strong system design")
    assert hired.status_code == 200
    last = hired.json()["stage_history"][-1]
    assert last["status"] == "hired"
    assert last["note"] == "Strong system design"
    assert "by" in last

    closed = await _move(client, app_id, "rejected", recruiter_headers)
    assert closed.status_code == 422


async def test_notes_are_recruiter_only(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    app_id = (await _apply(client, await seed_job(db_session), cand, headers)).json()["id"]

    url = f"/api/v1/applications/{app_id}/notes"
    created = await client.post(url, json={"body": "Great portfolio"}, headers=recruiter_headers)
    assert created.status_code == 201
    await client.post(url, json={"body": "Follow up on salary"}, headers=recruiter_headers)

    notes = (await client.get(url, headers=recruiter_headers)).json()
    assert [n["body"] for n in notes] == ["Follow up on salary", "Great portfolio"]
    assert (await client.get(url, headers=headers)).status_code == 403
    assert (await client.post(url, json={"body": "x"}, headers=headers)).status_code == 403


async def test_interviews(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    job = await seed_job(db_session, hiring_stages=["interview", "offer"])
    app_id = (await _apply(client, job, cand, headers)).json()["id"]
    url = f"/api/v1/applications/{app_id}/interviews"
    when = {"scheduled_at": "2026-12-10T10:00:00Z", "interviewer": "Grace"}

    # Not in the interview stage yet.
    assert (await client.post(url, json=when, headers=recruiter_headers)).status_code == 422
    await _move(client, app_id, "interview", recruiter_headers)

    first = await client.post(url, json=when, headers=recruiter_headers)
    assert first.status_code == 201, first.text
    second = await client.post(
        url, json={"scheduled_at": "2026-12-12T10:00:00Z"}, headers=recruiter_headers
    )
    assert [first.json()["round"], second.json()["round"]] == [1, 2]

    done = await client.patch(
        f"{url}/{first.json()['id']}",
        json={"status": "completed", "feedback": "Solid", "rating": 4},
        headers=recruiter_headers,
    )
    assert done.status_code == 200
    assert done.json()["rating"] == 4
    # A finished interview cannot be rescheduled.
    again = await client.patch(
        f"{url}/{first.json()['id']}",
        json={"scheduled_at": "2026-12-20T10:00:00Z"},
        headers=recruiter_headers,
    )
    assert again.status_code == 422

    # The candidate sees their schedule but not the feedback.
    mine = (await client.get(url, headers=headers)).json()
    assert len(mine) == 2
    assert mine[0]["feedback"] is None and mine[0]["rating"] is None
    full = (await client.get(url, headers=recruiter_headers)).json()
    assert full[0]["feedback"] == "Solid"

    # Candidates cannot schedule.
    assert (await client.post(url, json=when, headers=headers)).status_code == 403


async def test_recruiters_only_work_on_their_own_jobs(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    from tests.conftest import make_token

    owner_id, other_id = uuid.uuid4(), uuid.uuid4()
    owner = {"Authorization": f"Bearer {make_token('recruiter', str(owner_id))}"}
    other = {"Authorization": f"Bearer {make_token('recruiter', str(other_id))}"}
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    job = await seed_job(db_session, recruiter_id=owner_id)
    app_id = (await _apply(client, job, cand, headers)).json()["id"]

    assert (await client.get(f"/api/v1/applications/{app_id}", headers=other)).status_code == 403
    assert (await _move(client, app_id, "screening", other)).status_code == 403
    notes = f"/api/v1/applications/{app_id}/notes"
    assert (await client.post(notes, json={"body": "x"}, headers=other)).status_code == 403
    assert (await client.get("/api/v1/applications", headers=other)).json()["total"] == 0

    assert (await client.get("/api/v1/applications", headers=owner)).json()["total"] == 1
    assert (await _move(client, app_id, "screening", owner)).status_code == 200
