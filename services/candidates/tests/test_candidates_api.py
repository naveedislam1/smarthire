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
