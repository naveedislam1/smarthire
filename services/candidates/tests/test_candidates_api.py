"""Candidates service API tests."""

import uuid

from httpx import AsyncClient

Headers = dict[str, str]


async def _register(client: AsyncClient, headers: Headers, **overrides) -> dict:
    payload = {"email": "ada@example.com", "full_name": "Ada Lovelace"}
    payload.update(overrides)
    resp = await client.post("/api/v1/candidates", json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_register(client: AsyncClient, candidate_headers: Headers) -> None:
    body = await _register(client, candidate_headers)
    assert body["email"] == "ada@example.com"
    assert body["profile"] is None


async def test_register_requires_candidate_role(
    client: AsyncClient, recruiter_headers: Headers
) -> None:
    # Candidates self-register; a recruiter cannot create a candidate record.
    resp = await client.post(
        "/api/v1/candidates",
        json={"email": "ada@example.com", "full_name": "Ada"},
        headers=recruiter_headers,
    )
    assert resp.status_code == 403


async def test_register_twice_for_same_user_409(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    await _register(client, candidate_headers)
    resp = await client.post(
        "/api/v1/candidates",
        json={"email": "ada2@example.com", "full_name": "Ada Again"},
        headers=candidate_headers,
    )
    assert resp.status_code == 409


async def test_duplicate_email_409(
    client: AsyncClient,
    candidate_headers: Headers,
    other_candidate_headers: Headers,
) -> None:
    await _register(client, candidate_headers)
    # A different candidate reusing the same email → 409.
    resp = await client.post(
        "/api/v1/candidates",
        json={"email": "ada@example.com", "full_name": "Dup"},
        headers=other_candidate_headers,
    )
    assert resp.status_code == 409


async def test_profile_upsert_get(
    client: AsyncClient, candidate_headers: Headers
) -> None:
    cid = (await _register(client, candidate_headers))["id"]
    assert (
        await client.get(
            f"/api/v1/candidates/{cid}/profile", headers=candidate_headers
        )
    ).status_code == 404
    up = await client.put(
        f"/api/v1/candidates/{cid}/profile",
        json={"headline": "First programmer", "skills": ["math"]},
        headers=candidate_headers,
    )
    assert up.status_code == 200
    assert up.json()["skills"] == ["math"]


async def test_ownership_candidate_cannot_touch_another(
    client: AsyncClient,
    candidate_headers: Headers,
    other_candidate_headers: Headers,
    recruiter_headers: Headers,
) -> None:
    cid = (await _register(client, candidate_headers))["id"]

    # A different candidate cannot read, update, or profile-edit it.
    assert (
        await client.get(
            f"/api/v1/candidates/{cid}", headers=other_candidate_headers
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"/api/v1/candidates/{cid}",
            json={"full_name": "Hacker"},
            headers=other_candidate_headers,
        )
    ).status_code == 403

    # The owner can read it; a recruiter can view it too (the pool).
    assert (
        await client.get(f"/api/v1/candidates/{cid}", headers=candidate_headers)
    ).status_code == 200
    assert (
        await client.get(f"/api/v1/candidates/{cid}", headers=recruiter_headers)
    ).status_code == 200
    # ...but a recruiter cannot modify a candidate's personal data.
    assert (
        await client.patch(
            f"/api/v1/candidates/{cid}",
            json={"full_name": "By Recruiter"},
            headers=recruiter_headers,
        )
    ).status_code == 403


async def test_authz(client: AsyncClient, candidate_headers: Headers) -> None:
    assert (await client.get("/api/v1/candidates")).status_code == 401  # no token
    # candidate role cannot list the pool
    resp = await client.get("/api/v1/candidates", headers=candidate_headers)
    assert resp.status_code == 403


async def test_missing_404(client: AsyncClient, recruiter_headers: Headers) -> None:
    resp = await client.get(
        f"/api/v1/candidates/{uuid.uuid4()}", headers=recruiter_headers
    )
    assert resp.status_code == 404


def _docx(text: str) -> bytes:
    import io

    from docx import Document

    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


async def test_resume_upload_parses_into_profile(
    client: AsyncClient,
    candidate_headers: Headers,
    other_candidate_headers: Headers,
    recruiter_headers: Headers,
) -> None:
    cid = (await _register(client, candidate_headers))["id"]
    await client.put(
        f"/api/v1/candidates/{cid}/profile",
        json={"skills": ["leadership"]},
        headers=candidate_headers,
    )
    data = _docx("Backend engineer\n6 years building Python and Kafka services on AWS.")
    resp = await client.put(
        f"/api/v1/candidates/{cid}/resume",
        files={"file": ("cv.docx", data, "application/octet-stream")},
        headers=candidate_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["extracted_skills"] == ["python", "kafka", "aws"]
    assert body["extracted_experience_years"] == 6
    assert body["filename"] == "cv.docx"

    profile = (
        await client.get(f"/api/v1/candidates/{cid}/profile", headers=candidate_headers)
    ).json()
    assert profile["skills"] == ["leadership", "python", "kafka", "aws"]
    assert profile["experience_years"] == 6
    assert profile["resume_url"] == f"/api/v1/candidates/{cid}/resume"

    # Recruiters (and the owner) can download it; other candidates cannot.
    dl = await client.get(f"/api/v1/candidates/{cid}/resume", headers=recruiter_headers)
    assert dl.status_code == 200
    assert dl.content == data
    other = await client.get(
        f"/api/v1/candidates/{cid}/resume", headers=other_candidate_headers
    )
    assert other.status_code == 403
    # Another candidate cannot upload to this profile either.
    put = await client.put(
        f"/api/v1/candidates/{cid}/resume",
        files={"file": ("cv.txt", b"python", "text/plain")},
        headers=other_candidate_headers,
    )
    assert put.status_code == 403

    # Updating the profile later keeps the resume link.
    await client.put(
        f"/api/v1/candidates/{cid}/profile",
        json={"skills": ["python"]},
        headers=candidate_headers,
    )
    profile = (
        await client.get(f"/api/v1/candidates/{cid}/profile", headers=candidate_headers)
    ).json()
    assert profile["resume_url"] == f"/api/v1/candidates/{cid}/resume"


async def test_resume_rejects_bad_files(client: AsyncClient, candidate_headers: Headers) -> None:
    cid = (await _register(client, candidate_headers))["id"]
    bad_type = await client.put(
        f"/api/v1/candidates/{cid}/resume",
        files={"file": ("cv.png", b"\x89PNG", "image/png")},
        headers=candidate_headers,
    )
    assert bad_type.status_code == 422
    empty = await client.put(
        f"/api/v1/candidates/{cid}/resume",
        files={"file": ("cv.txt", b"", "text/plain")},
        headers=candidate_headers,
    )
    assert empty.status_code == 422
    missing = await client.get(f"/api/v1/candidates/{cid}/resume", headers=candidate_headers)
    assert missing.status_code == 404


async def test_upserted_event_carries_resume_text(
    client: AsyncClient, candidate_headers: Headers, db_session
) -> None:
    """candidate.upserted carries the (truncated) resume text for the AI assistant."""
    from smarthire_common.events import CANDIDATE_UPSERTED, OutboxEvent
    from sqlalchemy import select

    cid = (await _register(client, candidate_headers))["id"]
    resp = await client.put(
        f"/api/v1/candidates/{cid}/resume",
        files={"file": ("cv.docx", _docx("Python engineer with 4 years"), "application/x")},
        headers=candidate_headers,
    )
    assert resp.status_code == 200, resp.text
    rows = (
        await db_session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.type == CANDIDATE_UPSERTED)
            .order_by(OutboxEvent.created_at)
        )
    ).all()
    payloads = [r.payload["data"] for r in rows]
    assert payloads[0]["resume_text"] is None  # registered, no resume yet
    assert "Python engineer" in payloads[-1]["resume_text"]


def test_profile_read_model_accepts_more_skills_than_the_input_limit() -> None:
    """Resume parsing can merge many skills; reading them back must not fail."""
    import uuid
    from datetime import UTC, datetime

    import pytest
    from app.schemas import CandidateProfileRead, CandidateProfileUpsert
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        CandidateProfileUpsert(skills=[f"s{i}" for i in range(101)])
    row = CandidateProfileRead.model_validate(
        {
            "id": uuid.uuid4(),
            "candidate_id": uuid.uuid4(),
            "skills": [f"s{i}" for i in range(500)],
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        }
    )
    assert len(row.skills) == 500
