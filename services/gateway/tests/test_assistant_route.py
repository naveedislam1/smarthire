"""The `assistant` route: own breaker, long timeout, SSE relayed without buffering."""

import httpx
import pytest
from app import proxy
from httpx import AsyncClient


@pytest.fixture
def upstream(monkeypatch):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/down"):
            raise httpx.ConnectError("refused", request=request)
        body = b"event: delta\ndata: {\"text\": \"Hi\"}\n\nevent: final\ndata: {}\n\n"
        # A real (unread) byte stream, as a network response would be.
        return httpx.Response(
            200, stream=httpx.ByteStream(body), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return calls


async def test_assistant_sse_is_relayed(client: AsyncClient, upstream) -> None:
    resp = await client.post(
        "/api/v1/assistant/recruiter/resume-summary?stream=true",
        json={"candidate_id": "x"},
        headers={"Authorization": "Bearer t"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "event: final" in resp.text
    sent = upstream[0]
    assert sent.url.host == "localhost" and sent.url.port == 8009
    assert sent.url.params["stream"] == "true"
    assert sent.headers["authorization"] == "Bearer t"


async def test_assistant_down_returns_503(client: AsyncClient, upstream) -> None:
    resp = await client.get("/api/v1/assistant/down")
    assert resp.status_code == 503
    assert "ai-assistant unavailable" in resp.json()["detail"]
