"""Event contracts: producer-side validation and registry export."""

import json
import uuid

import pytest
from smarthire_common.events import TOPIC_JOB, TOPIC_SCORING, EventEnvelope
from smarthire_common.events.schemas import (
    CONTRACTS,
    EventContractError,
    envelope_schema,
    export,
    subject,
    validate_event,
)


def test_valid_event_passes() -> None:
    validate_event(
        EventEnvelope(type="job.upserted", data={"id": str(uuid.uuid4()), "status": "ready"}),
        TOPIC_JOB,
    )


def test_missing_or_mistyped_fields_are_rejected() -> None:
    with pytest.raises(EventContractError, match="status"):
        validate_event(EventEnvelope(type="job.upserted", data={"id": str(uuid.uuid4())}))
    with pytest.raises(EventContractError, match="id"):
        validate_event(EventEnvelope(type="job.deleted", data={"id": "not-a-uuid"}))
    scored = {
        "application_id": str(uuid.uuid4()),
        "job_id": str(uuid.uuid4()),
        "candidate_id": str(uuid.uuid4()),
        "score": 1.5,
        "matched_skills": [],
    }
    with pytest.raises(EventContractError, match="score"):
        validate_event(EventEnvelope(type="application.scored", data=scored))


def test_wrong_topic_and_unknown_types() -> None:
    env = EventEnvelope(type="job.deleted", data={"id": str(uuid.uuid4())})
    with pytest.raises(EventContractError, match="topic"):
        validate_event(env, TOPIC_SCORING)
    validate_event(EventEnvelope(type="something.new", data={}))  # no contract yet: allowed


def test_export_and_subjects(tmp_path) -> None:
    paths = export(tmp_path)
    assert len(paths) == len(CONTRACTS)
    schema = json.loads((tmp_path / "job.upserted.schema.json").read_text())
    assert schema == envelope_schema("job.upserted")
    assert subject("application.scored") == "scoring-events-application.scored"
