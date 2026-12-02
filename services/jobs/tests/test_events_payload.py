"""job.upserted carries what downstream read-models need (incl. the AI assistant)."""

import uuid

from app.enums import JobStatus
from app.events import _job_payload
from app.models import Job


def test_job_payload_includes_description_and_owner() -> None:
    rid = uuid.uuid4()
    job = Job(
        id=uuid.uuid4(), title="Engineer", description="Build APIs.", status=JobStatus.READY,
        required_skills=["python"], hiring_stages=[], mandatory_skills=[],
        extracted_keywords=[], recruiter_id=rid,
    )
    payload = _job_payload(job)
    assert payload["description"] == "Build APIs."
    assert payload["recruiter_id"] == str(rid)
    assert payload["status"] == "ready"
