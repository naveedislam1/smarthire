"""Input size limits must never break reading data stored before they existed."""

import uuid
from datetime import UTC, datetime

import pytest
from app.schemas import JobCreate, JobRead
from pydantic import ValidationError


def test_create_rejects_oversized_skills_and_description() -> None:
    base = {"title": "T", "description": "d", "required_skills": ["python"]}
    with pytest.raises(ValidationError):
        JobCreate(**{**base, "required_skills": ["x"] * 51})
    with pytest.raises(ValidationError):
        JobCreate(**{**base, "required_skills": ["y" * 65]})
    with pytest.raises(ValidationError):
        JobCreate(**{**base, "description": "z" * 50_001})
    assert JobCreate(**base).required_skills == ["python"]


def test_read_still_serialises_rows_stored_before_the_limits() -> None:
    legacy = {
        "id": uuid.uuid4(),
        "title": "Legacy job",
        "description": "d" * 60_000,
        "status": "ready",
        "required_skills": [f"skill-{i}" for i in range(5000)],
        "mandatory_skills": [f"m-{i}" for i in range(80)],
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    job = JobRead.model_validate(legacy)
    assert len(job.required_skills) == 5000
