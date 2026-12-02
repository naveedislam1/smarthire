"""NUL characters are refused with 422 instead of crashing PostgreSQL with a 500."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from smarthire_common.exceptions import register_exception_handlers


class Body(BaseModel):
    name: str


def _client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/echo")
    async def echo(body: Body) -> dict:
        return {"name": body.name}

    @app.get("/q")
    async def q(q: str = "") -> dict:
        return {"q": q}

    return TestClient(app)


def test_normal_json_still_works() -> None:
    r = _client().post("/echo", json={"name": "Ada"})
    assert r.status_code == 200 and r.json() == {"name": "Ada"}


def test_nul_in_json_body_rejected() -> None:
    r = _client().post("/echo", json={"name": "a\x00b"})
    assert r.status_code == 422


def test_escaped_nul_in_raw_json_rejected() -> None:
    r = _client().post(
        "/echo", content=b'{"name": "a\\u0000b"}', headers={"content-type": "application/json"}
    )
    assert r.status_code == 422


def test_nul_in_query_rejected() -> None:
    assert _client().get("/q", params={"q": "a\x00b"}).status_code == 422
    assert _client().get("/q?q=a%00b").status_code == 422


def test_query_without_nul_ok() -> None:
    assert _client().get("/q", params={"q": "python"}).json() == {"q": "python"}


def test_streaming_response_still_works_after_body_replay() -> None:
    """Regression: streaming endpoints poll receive() for disconnects; the body
    replay must hand over to the real receive, not recurse."""
    from fastapi.responses import StreamingResponse

    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/stream")
    async def stream(body: Body) -> StreamingResponse:
        async def gen():
            for part in ("a", "b", "c"):
                yield part

        return StreamingResponse(gen(), media_type="text/plain")

    r = TestClient(app).post("/stream", json={"name": "x"})
    assert r.status_code == 200 and r.text == "abc"
