"""Event contracts: one JSON Schema per event type, enforced by producers and
registered in the Schema Registry.

* **Enforced at the producer.** ``stage_event`` (every outbox write) calls
  :func:`validate_event`, so a service cannot emit an event that breaks its
  contract — the request fails in tests/CI instead of a consumer failing later.
* **Registered centrally.** ``python -m smarthire_common.events.schemas register``
  pushes every schema to a Confluent-compatible Schema Registry (subject =
  ``<topic>-<event type>``, ``schemaType: JSON``). The registry's compatibility
  check (``BACKWARD`` by default) rejects a change that would break existing
  consumers. ``... schemas export contracts/`` writes them as files for review.

Compatibility rules for evolving a contract: add optional fields freely; never
remove or rename a ``required`` field or change its type — publish a new event
type instead. ``additionalProperties`` stays open so older consumers ignore new
fields.
"""

from __future__ import annotations

import argparse
import json
import sys
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

from smarthire_common.events import (
    APPLICATION_CREATED,
    APPLICATION_INTERVIEW_SCHEDULED,
    APPLICATION_INTERVIEW_UPDATED,
    APPLICATION_SCORED,
    APPLICATION_STAGE_CHANGED,
    APPLICATION_WITHDRAWN,
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    EVENT_DEAD_LETTERED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_APPLICATION,
    TOPIC_CANDIDATE,
    TOPIC_DEAD_LETTER,
    TOPIC_JOB,
    TOPIC_SCORING,
    TOPIC_USER,
    USER_REGISTERED,
    EventEnvelope,
)

_UUID = {"type": "string", "format": "uuid"}
_OPT_STR = {"type": ["string", "null"]}
_STR_LIST = {"type": "array", "items": {"type": "string"}}


def _obj(required: dict, optional: dict | None = None) -> dict:
    return {
        "type": "object",
        "properties": {**required, **(optional or {})},
        "required": sorted(required),
        "additionalProperties": True,
    }


_APPLICATION = _obj(
    {"id": _UUID, "job_id": _UUID, "candidate_id": _UUID, "status": {"type": "string"}},
    {"job_title": _OPT_STR, "stage": _OPT_STR},
)
_INTERVIEW = _obj(
    {
        **{k: _APPLICATION["properties"][k] for k in _APPLICATION["required"]},
        "application_id": _UUID,
        "interview_id": _UUID,
        "round": {"type": "integer", "minimum": 1},
        "scheduled_at": {"type": "string"},
        "interview_status": {"type": "string"},
    }
)

# event type → (topic, JSON Schema of ``data``)
CONTRACTS: dict[str, tuple[str, dict]] = {
    USER_REGISTERED: (
        TOPIC_USER,
        _obj(
            {"id": _UUID, "role": {"enum": ["recruiter", "candidate"]}},
            {"email": {"type": "string"}, "full_name": _OPT_STR},
        ),
    ),
    CANDIDATE_UPSERTED: (
        TOPIC_CANDIDATE,
        _obj(
            {"id": _UUID, "skills": _STR_LIST},
            {
                "email": _OPT_STR,
                "full_name": _OPT_STR,
                "headline": _OPT_STR,
                "experience_years": {"type": ["integer", "null"]},
                "resume_text": _OPT_STR,
            },
        ),
    ),
    CANDIDATE_DELETED: (TOPIC_CANDIDATE, _obj({"id": _UUID})),
    JOB_UPSERTED: (
        TOPIC_JOB,
        _obj(
            {"id": _UUID, "status": {"type": "string"}},
            {
                "title": _OPT_STR,
                "required_skills": _STR_LIST,
                "extracted_keywords": _STR_LIST,
                "hiring_stages": _STR_LIST,
                "mandatory_skills": _STR_LIST,
                "min_experience_years": {"type": ["integer", "null"]},
                "recruiter_id": {"type": ["string", "null"]},
                "location": _OPT_STR,
                "employment_type": _OPT_STR,
                "description": _OPT_STR,
            },
        ),
    ),
    JOB_DELETED: (TOPIC_JOB, _obj({"id": _UUID})),
    APPLICATION_CREATED: (TOPIC_APPLICATION, _APPLICATION),
    APPLICATION_STAGE_CHANGED: (TOPIC_APPLICATION, _APPLICATION),
    APPLICATION_WITHDRAWN: (TOPIC_APPLICATION, _APPLICATION),
    APPLICATION_INTERVIEW_SCHEDULED: (TOPIC_APPLICATION, _INTERVIEW),
    APPLICATION_INTERVIEW_UPDATED: (TOPIC_APPLICATION, _INTERVIEW),
    APPLICATION_SCORED: (
        TOPIC_SCORING,
        _obj(
            {
                "application_id": _UUID,
                "job_id": _UUID,
                "candidate_id": _UUID,
                "score": {"type": "number", "minimum": 0, "maximum": 1},
                "matched_skills": _STR_LIST,
            },
            {"rescored": {"type": "boolean"}},
        ),
    ),
    EVENT_DEAD_LETTERED: (
        TOPIC_DEAD_LETTER,
        _obj(
            {
                "original_topic": {"type": "string"},
                "consumer_group": {"type": "string"},
                "error": {"type": "string"},
                "attempts": {"type": "integer"},
                "original_event": {"type": ["object", "string"]},
            }
        ),
    ),
}


class EventContractError(ValueError):
    """An event's payload does not match its registered contract."""


def envelope_schema(event_type: str) -> dict:
    """The full JSON Schema for one event type: the envelope with a typed ``data``."""
    _, data_schema = CONTRACTS[event_type]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": event_type,
        "type": "object",
        "properties": {
            "event_id": _UUID,
            "type": {"const": event_type},
            "occurred_at": {"type": "string"},
            "data": data_schema,
            "trace": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["event_id", "type", "occurred_at", "data"],
        "additionalProperties": True,
    }


@cache
def _validator(event_type: str) -> Draft202012Validator:
    return Draft202012Validator(
        envelope_schema(event_type), format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def validate_event(envelope: EventEnvelope, topic: str | None = None) -> None:
    """Raise :class:`EventContractError` if the event breaks its contract.

    Event types without a contract are allowed (new types are added here first),
    so validation never blocks an unrelated service.
    """
    contract = CONTRACTS.get(envelope.type)
    if contract is None:
        return
    expected_topic, _ = contract
    if topic is not None and topic != expected_topic:
        raise EventContractError(f"{envelope.type} belongs on topic {expected_topic}, not {topic}.")
    errors = sorted(
        _validator(envelope.type).iter_errors(envelope.model_dump(mode="json")),
        key=lambda e: list(e.path),
    )
    if errors:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors[:5]
        )
        raise EventContractError(f"{envelope.type} breaks its contract: {details}")


def subject(event_type: str) -> str:
    topic, _ = CONTRACTS[event_type]
    return f"{topic}-{event_type}"


def register_all(registry_url: str) -> dict[str, int]:
    """Register every contract with a Confluent-compatible Schema Registry →
    {subject: schema id}. Fails on an incompatible change."""
    import httpx

    ids: dict[str, int] = {}
    with httpx.Client(base_url=registry_url.rstrip("/"), timeout=10) as client:
        for event_type in CONTRACTS:
            resp = client.post(
                f"/subjects/{subject(event_type)}/versions",
                json={"schemaType": "JSON", "schema": json.dumps(envelope_schema(event_type))},
                headers={"Content-Type": "application/vnd.schemaregistry.v1+json"},
            )
            if resp.status_code >= 400:
                raise EventContractError(
                    f"Registry rejected {subject(event_type)}: {resp.status_code} {resp.text}"
                )
            ids[subject(event_type)] = resp.json()["id"]
    return ids


def export(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for event_type in CONTRACTS:
        path = directory / f"{event_type}.schema.json"
        path.write_text(json.dumps(envelope_schema(event_type), indent=2) + "\n")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SmartHire event contracts.")
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register", help="register all schemas with the Schema Registry")
    reg.add_argument("--url", default="http://localhost:8081")
    exp = sub.add_parser("export", help="write the schemas as JSON files")
    exp.add_argument("directory", type=Path)
    args = parser.parse_args(argv)

    if args.command == "register":
        for name, schema_id in register_all(args.url).items():
            print(f"{name}: id {schema_id}")
    else:
        for path in export(args.directory):
            print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
