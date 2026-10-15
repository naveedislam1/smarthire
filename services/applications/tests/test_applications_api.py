"""Applications service API tests (eligibility uses local read-models)."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import seed_candidate, seed_job

Headers = dict[str, str]


async def test_apply_ok(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, headers = candidate_user
    job = await seed_job(db_session, "ready")
    await seed_candidate(db_session, cand)
    resp = await client.post(
        "/api/v1/applications",
        json={"job_id": str(job), "candidate_id": str(cand)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "applied"


async def test_apply_on_behalf_of_another_forbidden(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    _, headers = candidate_user
    job = await seed_job(db_session, "ready")
    other = await seed_candidate(db_session)  # a different candidate
    resp = await client.post(
        "/api/v1/applications",
        json={"job_id": str(job), "candidate_id": str(other)},
        headers=headers,
    )
    assert resp.status_code == 403


async def test_duplicate_409(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, headers = candidate_user
    job = await seed_job(db_session)
    await seed_candidate(db_session, cand)
    body = {"job_id": str(job), "candidate_id": str(cand)}
    first = await client.post("/api/v1/applications", json=body, headers=headers)
    assert first.status_code == 201
    dup = await client.post("/api/v1/applications", json=body, headers=headers)
    assert dup.status_code == 409


async def test_idempotent_retry(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, headers = candidate_user
    job = await seed_job(db_session)
    await seed_candidate(db_session, cand)
    body = {"job_id": str(job), "candidate_id": str(cand)}
    hdrs = {**headers, "Idempotency-Key": "k1"}
    first = await client.post("/api/v1/applications", json=body, headers=hdrs)
    second = await client.post("/api/v1/applications", json=body, headers=hdrs)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


async def test_eligibility_unknown_or_not_ready(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
) -> None:
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    # Unknown job (no read-model row) → 422
    resp = await client.post(
        "/api/v1/applications",
        json={"job_id": str(uuid.uuid4()), "candidate_id": str(cand)},
        headers=headers,
    )
    assert resp.status_code == 422
    # Draft job → not applyable
    draft = await seed_job(db_session, "draft")
    resp2 = await client.post(
        "/api/v1/applications",
        json={"job_id": str(draft), "candidate_id": str(cand)},
        headers=headers,
    )
    assert resp2.status_code == 422


async def test_limit(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "max_active_applications", 1)
    cand, headers = candidate_user
    await seed_candidate(db_session, cand)
    j1 = await seed_job(db_session)
    j2 = await seed_job(db_session)
    ok = await client.post(
        "/api/v1/applications",
        json={"job_id": str(j1), "candidate_id": str(cand)},
        headers=headers,
    )
    assert ok.status_code == 201
    over = await client.post(
        "/api/v1/applications",
        json={"job_id": str(j2), "candidate_id": str(cand)},
        headers=headers,
    )
    assert over.status_code == 422


async def test_stage_and_authz(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    cand, headers = candidate_user
    job = await seed_job(db_session)
    await seed_candidate(db_session, cand)
    app_id = (
        await client.post(
            "/api/v1/applications",
            json={"job_id": str(job), "candidate_id": str(cand)},
            headers=headers,
        )
    ).json()["id"]

    # recruiter advances applied -> screening
    ok = await client.patch(
        f"/api/v1/applications/{app_id}/stage",
        json={"status": "screening"},
        headers=recruiter_headers,
    )
    assert ok.status_code == 200
    # candidate cannot advance
    forbidden = await client.patch(
        f"/api/v1/applications/{app_id}/stage",
        json={"status": "interview"},
        headers=headers,
    )
    assert forbidden.status_code == 403
    # invalid jump screening -> offer
    bad = await client.patch(
        f"/api/v1/applications/{app_id}/stage",
        json={"status": "offer"},
        headers=recruiter_headers,
    )
    assert bad.status_code == 422


async def test_ownership_get_and_withdraw(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    from tests.conftest import make_token

    cand, headers = candidate_user
    job = await seed_job(db_session)
    await seed_candidate(db_session, cand)
    app_id = (
        await client.post(
            "/api/v1/applications",
            json={"job_id": str(job), "candidate_id": str(cand)},
            headers=headers,
        )
    ).json()["id"]

    # Owner can read it; a different candidate cannot.
    assert (
        await client.get(f"/api/v1/applications/{app_id}", headers=headers)
    ).status_code == 200
    other = {"Authorization": f"Bearer {make_token('candidate')}"}
    assert (
        await client.get(f"/api/v1/applications/{app_id}", headers=other)
    ).status_code == 403
    # Recruiter can read any application.
    assert (
        await client.get(f"/api/v1/applications/{app_id}", headers=recruiter_headers)
    ).status_code == 200

    # A different candidate cannot withdraw it; the owner can.
    assert (
        await client.post(
            f"/api/v1/applications/{app_id}/withdraw", headers=other
        )
    ).status_code == 403
    done = await client.post(
        f"/api/v1/applications/{app_id}/withdraw", headers=headers
    )
    assert done.status_code == 200
    assert done.json()["status"] == "withdrawn"


async def test_list_scoped_to_own_for_candidate(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, Headers],
    recruiter_headers: Headers,
) -> None:
    from tests.conftest import make_token

    cand, headers = candidate_user
    job = await seed_job(db_session)
    await seed_candidate(db_session, cand)
    await client.post(
        "/api/v1/applications",
        json={"job_id": str(job), "candidate_id": str(cand)},
        headers=headers,
    )
    # Candidate sees only their own; a different candidate sees none.
    mine = await client.get("/api/v1/applications", headers=headers)
    assert mine.status_code == 200 and mine.json()["total"] == 1
    other = {"Authorization": f"Bearer {make_token('candidate')}"}
    theirs = await client.get("/api/v1/applications", headers=other)
    assert theirs.status_code == 200 and theirs.json()["total"] == 0
    # Recruiter sees all.
    allv = await client.get("/api/v1/applications", headers=recruiter_headers)
    assert allv.status_code == 200 and allv.json()["total"] == 1


async def test_unauthenticated(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/applications")).status_code == 401
