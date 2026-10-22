"""Notifications API: candidates see only their own; recruiters query any."""

import uuid

from app.models import Notification
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession


async def _seed(session: AsyncSession, candidate_id: uuid.UUID, n: int) -> None:
    for i in range(n):
        session.add(
            Notification(
                candidate_id=candidate_id,
                type="application_received",
                message=f"msg {i}",
            )
        )
    await session.commit()


async def test_candidate_sees_only_their_own(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, dict[str, str]],
) -> None:
    me, headers = candidate_user
    other = uuid.uuid4()
    await _seed(db_session, me, 2)
    await _seed(db_session, other, 3)

    resp = await client.get("/api/v1/notifications", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert {item["candidate_id"] for item in body["items"]} == {str(me)}


async def test_candidate_cannot_see_others_via_query_param(
    client: AsyncClient,
    db_session: AsyncSession,
    candidate_user: tuple[uuid.UUID, dict[str, str]],
) -> None:
    me, headers = candidate_user
    other = uuid.uuid4()
    await _seed(db_session, me, 1)
    await _seed(db_session, other, 4)

    # A candidate passing someone else's candidate_id is still forced to their own.
    resp = await client.get(
        f"/api/v1/notifications?candidate_id={other}", headers=headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert {item["candidate_id"] for item in body["items"]} == {str(me)}


async def test_recruiter_can_query_any_candidate(
    client: AsyncClient,
    db_session: AsyncSession,
    recruiter_headers: dict[str, str],
) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    await _seed(db_session, a, 2)
    await _seed(db_session, b, 3)

    resp = await client.get(
        f"/api/v1/notifications?candidate_id={a}", headers=recruiter_headers
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 2

    # And listing all (no candidate_id) returns everything.
    resp_all = await client.get("/api/v1/notifications", headers=recruiter_headers)
    assert resp_all.status_code == 200
    assert resp_all.json()["total"] == 5


async def test_requires_token(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/notifications")
    assert resp.status_code == 401
