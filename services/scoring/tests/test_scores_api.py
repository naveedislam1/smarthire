"""Scoring service API tests (ownership + candidate scoping)."""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import make_token, seed_score

Headers = dict[str, str]


async def test_get_score_as_owner_and_recruiter(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    app_id = await seed_score(
        db_session, candidate_id=cand, score=0.75, matched_skills=["python", "sql"]
    )

    # Owner can read it.
    owner = await client.get(f"/api/v1/scores/{app_id}", headers=headers)
    assert owner.status_code == 200, owner.text
    assert owner.json()["score"] == 0.75
    assert owner.json()["matched_skills"] == ["python", "sql"]

    # Recruiter can read any score.
    rec = await client.get(f"/api/v1/scores/{app_id}", headers=recruiter_headers)
    assert rec.status_code == 200


async def test_get_score_other_candidate_forbidden(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, _ = candidate_user
    app_id = await seed_score(db_session, candidate_id=cand)
    other = {"Authorization": f"Bearer {make_token('candidate')}"}
    resp = await client.get(f"/api/v1/scores/{app_id}", headers=other)
    assert resp.status_code == 403


async def test_get_missing_score_404(client: AsyncClient, recruiter_headers: Headers) -> None:
    resp = await client.get(f"/api/v1/scores/{uuid.uuid4()}", headers=recruiter_headers)
    assert resp.status_code == 404


async def test_unauthenticated(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/scores")).status_code == 401


async def test_list_scoped_to_own_for_candidate(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    await seed_score(db_session, candidate_id=cand)
    await seed_score(db_session, candidate_id=uuid.uuid4())  # another candidate

    # Candidate sees only their own score.
    mine = await client.get("/api/v1/scores", headers=headers)
    assert mine.status_code == 200
    body = mine.json()
    assert body["total"] == 1
    assert body["items"][0]["candidate_id"] == str(cand)

    # A different candidate sees none of these.
    other = {"Authorization": f"Bearer {make_token('candidate')}"}
    theirs = await client.get("/api/v1/scores", headers=other)
    assert theirs.status_code == 200 and theirs.json()["total"] == 0

    # Recruiter sees all.
    allv = await client.get("/api/v1/scores", headers=recruiter_headers)
    assert allv.status_code == 200 and allv.json()["total"] == 2


async def test_recruiters_only_read_scores_for_their_jobs(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    from app.models import JobRef

    owner_id = uuid.uuid4()
    job_id = uuid.uuid4()
    db_session.add(JobRef(id=job_id, recruiter_id=owner_id, required_skills=["python"]))
    await db_session.commit()
    app_id = await seed_score(db_session, candidate_id=uuid.uuid4(), job_id=job_id)

    owner = {"Authorization": f"Bearer {make_token('recruiter', str(owner_id))}"}
    other = {"Authorization": f"Bearer {make_token('recruiter')}"}
    assert (await client.get(f"/api/v1/scores/{app_id}", headers=owner)).status_code == 200
    assert (await client.get(f"/api/v1/scores/{app_id}", headers=other)).status_code == 403
    assert (await client.get("/api/v1/scores", headers=owner)).json()["total"] == 1
    assert (await client.get("/api/v1/scores", headers=other)).json()["total"] == 0
