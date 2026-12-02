"""AI assistant test fixtures: ephemeral RS256 keys, file-backed SQLite, offline LLM.

No network: the LLM is the deterministic OfflineProvider and semantic retrieval
is a FakeRetriever, so tests never call the Anthropic API, Qdrant or Kafka.
"""

import os
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PRIVATE_PEM = _key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
_PUBLIC_PEM = (
    _key.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)
os.environ["JWT_PUBLIC_KEY"] = _PUBLIC_PEM
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["LLM_PROVIDER"] = "offline"
os.environ["WORKER_ENABLED"] = "false"
os.environ["RETRIEVAL_ENABLED"] = "false"

from collections.abc import AsyncGenerator  # noqa: E402

import app.models  # noqa: E402,F401
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from app.database import Base, get_session_factory  # noqa: E402
from app.dependencies import get_provider_dep, get_retriever_dep  # noqa: E402
from app.llm import OfflineProvider  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import CandidateDoc, JobDoc, ScoreDoc  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from smarthire_common.security import create_access_token  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


class FakeRetriever:
    """Semantic search stand-in: returns the configured {candidate_id: similarity}."""

    def __init__(self) -> None:
        self.hits: dict[str, float] = {}
        self.queries: list[str] = []

    async def search(self, text: str, limit: int) -> dict[str, float]:
        self.queries.append(text)
        return dict(list(self.hits.items())[:limit])


def make_token(role: str, subject: str | None = None) -> str:
    return create_access_token(
        subject=subject or str(uuid.uuid4()),
        role=role,
        private_key=_PRIVATE_PEM,
        algorithm="RS256",
        expires_minutes=15,
    )


def auth(role: str, user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(role, str(user_id))}"}


@pytest_asyncio.fixture
async def factory(tmp_path) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'assistant.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def retriever() -> FakeRetriever:
    return FakeRetriever()


@pytest_asyncio.fixture
async def client(factory, retriever) -> AsyncGenerator[AsyncClient, None]:
    app = create_app()
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_retriever_dep] = lambda: retriever
    app.dependency_overrides[get_provider_dep] = lambda: OfflineProvider()
    # The lifespan (Kafka, worker) is not started: ASGITransport skips it.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
def recruiter_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def recruiter_headers(recruiter_id) -> dict[str, str]:
    return auth("recruiter", recruiter_id)


async def seed_job(factory, **overrides) -> JobDoc:
    values = {
        "id": uuid.uuid4(),
        "status": "ready",
        "title": "Backend Engineer",
        "description": "Build Python APIs on FastAPI and Postgres.",
        "required_skills": ["Python", "FastAPI", "PostgreSQL"],
        "mandatory_skills": ["Python"],
        "extracted_keywords": ["backend", "api"],
        "hiring_stages": ["screening", "interview"],
        "min_experience_years": 2,
        "recruiter_id": None,
    }
    values.update(overrides)
    async with factory() as s:
        job = JobDoc(**values)
        s.add(job)
        await s.commit()
        return job


async def seed_candidate(factory, **overrides) -> CandidateDoc:
    values = {
        "id": uuid.uuid4(),
        "email": "ada@example.com",
        "full_name": "Ada Lovelace",
        "headline": "Python developer",
        "bio": "APIs and data.",
        "skills": ["python", "fastapi"],
        "experience_years": 3,
        "resume_text": "Ada has built Python services for 3 years.",
    }
    values.update(overrides)
    async with factory() as s:
        cand = CandidateDoc(**values)
        s.add(cand)
        await s.commit()
        return cand


async def seed_score(factory, job_id, candidate_id, score: float = 0.67) -> None:
    async with factory() as s:
        s.add(ScoreDoc(application_id=uuid.uuid4(), job_id=job_id, candidate_id=candidate_id,
                       score=score, matched_skills=["python"]))
        await s.commit()
