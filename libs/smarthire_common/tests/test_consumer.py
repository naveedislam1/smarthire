"""process_record: retry, dead-letter, and never lose a message."""

import pytest
from smarthire_common.events import (
    EVENT_DEAD_LETTERED,
    TOPIC_DEAD_LETTER,
    EventEnvelope,
)
from smarthire_common.events.consumer import process_record


class DeadLetters:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[EventEnvelope] = []
        self.fail = fail

    async def __call__(self, env: EventEnvelope) -> None:
        if self.fail:
            raise ConnectionError("kafka down")
        self.sent.append(env)


def _value(event_type: str = "job.upserted") -> tuple[EventEnvelope, bytes]:
    env = EventEnvelope(type=event_type, data={"id": "1"})
    return env, env.model_dump_json().encode()


async def _run(value, handler, dlq, topic="job-events"):
    return await process_record(
        value, topic=topic, group="g", handler=handler, dead_letter=dlq,
        max_attempts=3, backoff_seconds=0,
    )


async def test_success_is_handled_once() -> None:
    calls = []

    async def handler(env):
        calls.append(env.event_id)

    env, value = _value()
    assert await _run(value, handler, DeadLetters()) == "ok"
    assert calls == [env.event_id]


async def test_transient_failure_is_retried() -> None:
    attempts = 0

    async def handler(env):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("db blip")

    dlq = DeadLetters()
    assert await _run(_value()[1], handler, dlq) == "ok"
    assert attempts == 3
    assert dlq.sent == []


async def test_persistent_failure_is_dead_lettered() -> None:
    async def handler(env):
        raise RuntimeError("boom")

    env, value = _value()
    dlq = DeadLetters()
    assert await _run(value, handler, dlq) == "dead_lettered"
    [dead] = dlq.sent
    assert dead.type == EVENT_DEAD_LETTERED
    assert dead.data["original_topic"] == "job-events"
    assert dead.data["consumer_group"] == "g"
    assert dead.data["attempts"] == 3
    assert "boom" in dead.data["error"]
    assert dead.data["original_event"]["event_id"] == str(env.event_id)


async def test_unreadable_message_is_dead_lettered_without_retry() -> None:
    async def handler(env):  # pragma: no cover - never called
        raise AssertionError

    dlq = DeadLetters()
    assert await _run(b"not json", handler, dlq) == "dead_lettered"
    assert dlq.sent[0].data["original_event"] == "not json"


async def test_dead_letter_failure_raises_so_offset_is_not_committed() -> None:
    async def handler(env):
        raise RuntimeError("boom")

    with pytest.raises(ConnectionError):
        await _run(_value()[1], handler, DeadLetters(fail=True))


async def test_dead_letter_topic_never_loops() -> None:
    async def handler(env):
        raise RuntimeError("boom")

    dlq = DeadLetters()
    result = await _run(_value(EVENT_DEAD_LETTERED)[1], handler, dlq, topic=TOPIC_DEAD_LETTER)
    assert result == "dropped"
    assert dlq.sent == []
