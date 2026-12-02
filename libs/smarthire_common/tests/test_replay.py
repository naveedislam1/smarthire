"""Dead-letter replay selection and partition keys."""

from smarthire_common.events import EventEnvelope
from smarthire_common.events.consumer import dead_letter_envelope
from smarthire_common.events.producer import partition_key
from smarthire_common.events.replay import select_replays


def _dead(event: EventEnvelope | bytes, group: str = "scoring") -> EventEnvelope:
    return dead_letter_envelope(
        topic="application-events",
        group=group,
        error=RuntimeError("db down"),
        attempts=4,
        original=event,
    )


def test_selects_by_group_and_type_and_dedupes() -> None:
    created = EventEnvelope(type="application.created", data={"id": "a1"})
    moved = EventEnvelope(type="application.stage_changed", data={"id": "a1"})
    dead = [_dead(created), _dead(created), _dead(moved, "notifications"), _dead(b"junk")]

    everything, broken = select_replays(dead)
    assert {c.original.event_id for c in everything} == {created.event_id, moved.event_id}
    assert len(broken) == 1

    only_scoring, _ = select_replays(dead, group="scoring")
    assert [c.original.event_id for c in only_scoring] == [created.event_id]
    assert only_scoring[0].topic == "application-events"
    only_moves, _ = select_replays(dead, event_type="application.stage_changed")
    assert [c.group for c in only_moves] == ["notifications"]


def test_partition_key_is_the_aggregate_id() -> None:
    assert partition_key(EventEnvelope(type="x", data={"id": "j1"})) == b"j1"
    scored = EventEnvelope(type="x", data={"application_id": "a1", "job_id": "j1"})
    assert partition_key(scored) == b"a1"
    assert partition_key(EventEnvelope(type="x", data={})) is None
