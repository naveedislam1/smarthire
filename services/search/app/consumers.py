"""Kafka consumer that maintains the Qdrant search index.

This is a *terminal* consumer: it only reads ``job.*`` / ``candidate.*`` events
and writes vectors to Qdrant — no outbox, no publisher. Handlers are idempotent
(upsert/delete by id), so redelivered events are safe.

Indexing policy:
  * A job is searchable only when ``status == "ready"``; any other status
    removes it from the index (so drafts/failed jobs never surface).
  * Candidates are indexed on every upsert.
Entities whose searchable text is empty are skipped / removed.
"""

from __future__ import annotations

from smarthire_common.events import (
    CANDIDATE_DELETED,
    CANDIDATE_UPSERTED,
    JOB_DELETED,
    JOB_UPSERTED,
    TOPIC_CANDIDATE,
    TOPIC_JOB,
    EventEnvelope,
    run_consumer,
)
from smarthire_common.logging import get_logger

import app.embedder as embedder_module
import app.vectorstore as vectorstore_module
from app.vectorstore import (
    COLLECTION_CANDIDATES,
    COLLECTION_JOBS,
    delete,
    upsert,
)

logger = get_logger(__name__)

CONSUMER_GROUP = "search"


async def handle_event(env: EventEnvelope) -> None:
    client = vectorstore_module.get_client()
    data = env.data

    if env.type == JOB_UPSERTED:
        job_id = str(data["id"])
        if data.get("status") != "ready":
            # Non-ready jobs must not be searchable.
            delete(COLLECTION_JOBS, job_id, client=client)
            return
        title = data.get("title") or ""
        required_skills = data.get("required_skills") or []
        extracted_keywords = data.get("extracted_keywords") or []
        text = " ".join([title, *required_skills, *extracted_keywords]).strip()
        if not text:
            delete(COLLECTION_JOBS, job_id, client=client)
            return
        vector = embedder_module.get_embedder().embed([text])[0]
        upsert(
            COLLECTION_JOBS,
            job_id,
            vector,
            {"id": job_id, "title": title, "required_skills": required_skills,
             "status": data.get("status")},
            client=client,
        )

    elif env.type == JOB_DELETED:
        delete(COLLECTION_JOBS, str(data["id"]), client=client)

    elif env.type == CANDIDATE_UPSERTED:
        cid = str(data["id"])
        headline = data.get("headline") or ""
        bio = data.get("bio") or ""
        skills = data.get("skills") or []
        text = " ".join([headline, bio, *skills]).strip()
        if not text:
            delete(COLLECTION_CANDIDATES, cid, client=client)
            return
        vector = embedder_module.get_embedder().embed([text])[0]
        upsert(
            COLLECTION_CANDIDATES,
            cid,
            vector,
            {"id": cid, "headline": headline, "skills": skills},
            client=client,
        )

    elif env.type == CANDIDATE_DELETED:
        delete(COLLECTION_CANDIDATES, str(data["id"]), client=client)


async def run_search_consumer(bootstrap_servers: str) -> None:
    await run_consumer(
        bootstrap_servers=bootstrap_servers,
        topics=[TOPIC_JOB, TOPIC_CANDIDATE],
        group_id=CONSUMER_GROUP,
        handler=handle_event,
    )
