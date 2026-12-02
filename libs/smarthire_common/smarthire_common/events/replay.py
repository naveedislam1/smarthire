"""Replay dead-lettered events back onto their original topic.

    uv run python -m smarthire_common.events.replay --bootstrap localhost:9094 \\
        [--group scoring] [--type application.created] [--since 2026-12-01T00:00] \\
        [--execute]

A consumer that fails an event ``max_attempts`` times publishes a
``system.dead_lettered`` envelope (holding the original event, its topic, the
consumer group and the error) to ``dead-letter-events``. Once the cause is fixed,
this tool reads that topic from the beginning, picks the matching entries and
re-publishes each **original** event (same ``event_id``) to its original topic.

Dry run by default: it lists what it would replay. Pass ``--execute`` to send.

Replayed events reach every consumer group on that topic, not just the one that
failed. That is safe because every handler is idempotent (upserts keyed by id;
notifications deduplicate on ``event_id``). Entries whose original event could not
be parsed are reported and skipped.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import datetime

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from smarthire_common.events import EVENT_DEAD_LETTERED, TOPIC_DEAD_LETTER, EventEnvelope
from smarthire_common.events.producer import partition_key


@dataclass
class Candidate:
    topic: str
    group: str
    error: str
    original: EventEnvelope
    dead_at: datetime


def select_replays(
    dead_letters: list[EventEnvelope],
    *,
    group: str | None = None,
    event_type: str | None = None,
    since: datetime | None = None,
) -> tuple[list[Candidate], list[EventEnvelope]]:
    """Pick the dead letters to replay → (replayable, unparseable). The latest
    entry wins when the same event was dead-lettered more than once."""
    chosen: dict[uuid.UUID, Candidate] = {}
    broken: list[EventEnvelope] = []
    for env in dead_letters:
        if env.type != EVENT_DEAD_LETTERED:
            continue
        data = env.data
        if group and data.get("consumer_group") != group:
            continue
        if since and env.occurred_at < since:
            continue
        original = data.get("original_event")
        if not isinstance(original, dict):
            broken.append(env)
            continue
        try:
            event = EventEnvelope(**original)
        except Exception:
            broken.append(env)
            continue
        if event_type and event.type != event_type:
            continue
        chosen[event.event_id] = Candidate(
            topic=data["original_topic"],
            group=data.get("consumer_group", "?"),
            error=str(data.get("error", ""))[:120],
            original=event,
            dead_at=env.occurred_at,
        )
    return list(chosen.values()), broken


async def _read_dead_letters(bootstrap: str, idle_seconds: float = 3.0) -> list[EventEnvelope]:
    consumer = AIOKafkaConsumer(
        TOPIC_DEAD_LETTER,
        bootstrap_servers=bootstrap,
        group_id=None,  # no committed offsets: always read the whole topic
        auto_offset_reset="earliest",
        enable_auto_commit=False,
    )
    await consumer.start()
    out: list[EventEnvelope] = []
    try:
        while True:
            batch = await consumer.getmany(timeout_ms=int(idle_seconds * 1000))
            if not batch:
                break
            for records in batch.values():
                for msg in records:
                    try:
                        out.append(EventEnvelope(**json.loads(msg.value)))
                    except Exception:  # noqa: S112 - not ours; skip
                        continue
    finally:
        await consumer.stop()
    return out


async def main() -> None:
    parser = argparse.ArgumentParser(description="Replay dead-lettered events.")
    parser.add_argument("--bootstrap", default="localhost:9094")
    parser.add_argument("--group", help="only events a given consumer group failed")
    parser.add_argument("--type", dest="event_type", help="only this event type")
    parser.add_argument("--since", type=datetime.fromisoformat, help="ISO time (UTC)")
    parser.add_argument("--execute", action="store_true", help="actually re-publish")
    args = parser.parse_args()
    since = args.since
    if since is not None and since.tzinfo is None:
        from datetime import UTC

        since = since.replace(tzinfo=UTC)

    dead = await _read_dead_letters(args.bootstrap)
    replays, broken = select_replays(
        dead, group=args.group, event_type=args.event_type, since=since
    )
    for c in replays:
        print(
            f"{c.dead_at:%Y-%m-%d %H:%M:%S} {c.group:<24} {c.topic:<20} "
            f"{c.original.type:<28} {c.original.event_id}  ({c.error})"
        )
    for env in broken:
        print(f"SKIP unparseable original event in dead letter {env.event_id}")
    print(f"{len(replays)} event(s) to replay, {len(broken)} skipped.")
    if not args.execute:
        print("Dry run — pass --execute to re-publish.")
        return

    producer = AIOKafkaProducer(bootstrap_servers=args.bootstrap)
    await producer.start()
    try:
        for c in replays:
            await producer.send_and_wait(
                c.topic, c.original.model_dump_json().encode(), key=partition_key(c.original)
            )
    finally:
        await producer.stop()
    print(f"Replayed {len(replays)} event(s).")


if __name__ == "__main__":
    asyncio.run(main())
