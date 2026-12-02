"""End-to-end check of the running platform, through the gateway.

    docker compose up -d --build
    uv run python scripts/e2e.py [--base-url http://localhost:8080]

Walks every service the way a real user would and asserts on each result:
auth → candidates (profile + resume) → jobs (create, ownership, publish via
Temporal, search/visibility) → applications (apply, eligibility, duplicates,
stages, notes, interviews, recruiter scoping) → scoring (async, via Kafka) →
notifications (in-app + Celery email in Mailpit) → analytics (metrics, MongoDB
timeline) → semantic search (Qdrant) → AI assistant (every capability, async
task, SSE stream) → Schema Registry. Exits non-zero on the first failure.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx

PASSWORD = "e2e-pass-12345"
results: list[tuple[str, bool, str]] = []


class Fail(Exception):
    pass


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  — ' + detail if detail else ''}")
    if not ok:
        raise Fail(name)


async def wait_for(
    what: str, probe: Callable[[], Awaitable[bool]], timeout: float = 90, every: float = 1.0
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if await probe():
                return
        except httpx.HTTPError:
            pass
        await asyncio.sleep(every)
    check(what, False, f"not reached within {timeout:.0f}s")


async def user(c: httpx.AsyncClient, role: str) -> tuple[str, str, dict[str, str]]:
    email = f"e2e-{role}-{uuid.uuid4().hex[:8]}@example.com"
    r = await c.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": f"E2E {role}", "role": role},
    )
    check(f"auth: register {role}", r.status_code == 201, str(r.status_code))
    r = await c.post("/api/v1/auth/login", data={"username": email, "password": PASSWORD})
    check(f"auth: login {role}", r.status_code == 200, str(r.status_code))
    tok = r.json()["access_token"]
    me = await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    check(f"auth: me {role}", me.status_code == 200 and me.json()["role"] == role)
    return me.json()["id"], email, {"Authorization": f"Bearer {tok}"}


async def run(base: str, mailpit: str, registry: str) -> None:
    async with httpx.AsyncClient(base_url=base, timeout=60) as c:
        r = await c.get("/health")
        check("gateway: health", r.status_code == 200, str(r.status_code))

        # --- users ---
        rec_id, _, rec = await user(c, "recruiter")
        _, _, rec2 = await user(c, "recruiter")
        cand_id, cand_email, cand = await user(c, "candidate")

        # --- candidates ---
        r = await c.post(
            "/api/v1/candidates",
            json={"email": cand_email, "full_name": "E2E Candidate"},
            headers=cand,
        )
        check("candidates: create", r.status_code == 201, f"{r.status_code} {r.text[:120]}")
        r = await c.put(
            f"/api/v1/candidates/{cand_id}/profile",
            json={
                "headline": "Backend engineer — Python, Kafka, PostgreSQL",
                "skills": ["python", "fastapi", "kafka"],
                "experience_years": 5,
            },
            headers=cand,
        )
        check("candidates: profile", r.status_code == 200, str(r.status_code))
        resume = (
            b"E2E Candidate\nBackend engineer. 5 years of experience.\n"
            b"Skills: Python, FastAPI, Kafka, PostgreSQL, Docker, AWS.\n"
        )
        r = await c.put(
            f"/api/v1/candidates/{cand_id}/resume",
            files={"file": ("resume.txt", resume, "text/plain")},
            headers=cand,
        )
        check("candidates: resume upload", r.status_code == 200, f"{r.status_code} {r.text[:120]}")
        prof = (await c.get(f"/api/v1/candidates/{cand_id}/profile", headers=cand)).json()
        check(
            "candidates: resume skills merged",
            "postgresql" in [s.lower() for s in prof["skills"]],
            str(prof["skills"]),
        )

        # --- jobs ---
        r = await c.post(
            "/api/v1/jobs",
            json={
                "title": "E2E Backend Engineer",
                "description": "Build Python and FastAPI services with Kafka and PostgreSQL.",
                "required_skills": ["python", "kafka", "postgresql"],
                "mandatory_skills": ["python"],
                "min_experience_years": 2,
                "location": "Remote",
            },
            headers=rec,
        )
        check("jobs: create draft", r.status_code == 201, f"{r.status_code} {r.text[:160]}")
        job_id = r.json()["id"]
        r = await c.get(f"/api/v1/jobs/{job_id}", headers=cand)
        check("jobs: draft hidden from candidates", r.status_code == 404, str(r.status_code))
        r = await c.patch(f"/api/v1/jobs/{job_id}", json={"title": "Hijack"}, headers=rec2)
        check("jobs: other recruiter cannot edit", r.status_code == 403, str(r.status_code))
        r = await c.post(f"/api/v1/jobs/{job_id}/publish", headers=rec)
        check("jobs: publish accepted", r.status_code == 202, str(r.status_code))

        async def job_ready() -> bool:
            s = (await c.get(f"/api/v1/jobs/{job_id}", headers=rec)).json()["status"]
            if s == "failed":
                check("jobs: Temporal publishing workflow", False, "status=failed")
            return s == "ready"

        await wait_for("jobs: Temporal publishing workflow", job_ready, timeout=120)
        check("jobs: Temporal publishing workflow", True, "ready")
        r = await c.get("/api/v1/jobs", params={"skill": "kafka", "q": "E2E"}, headers=cand)
        check(
            "jobs: candidate search finds published job",
            any(j["id"] == job_id for j in r.json()["items"]),
        )

        # --- applications ---
        await asyncio.sleep(3)  # job/candidate events reach the applications read-model

        async def apply() -> httpx.Response:
            return await c.post(
                "/api/v1/applications",
                json={"job_id": job_id, "candidate_id": cand_id},
                headers=cand,
            )

        app_resp: dict = {}

        async def applied() -> bool:
            r = await apply()
            if r.status_code == 201:
                app_resp.update(r.json())
                return True
            return False

        await wait_for("applications: apply", applied, timeout=60, every=2)
        check("applications: apply", True, app_resp["status"])
        app_id = app_resp["id"]
        r = await apply()
        check("applications: duplicate rejected", r.status_code == 409, str(r.status_code))
        r = await c.get(f"/api/v1/applications/{app_id}", headers=rec2)
        check(
            "applications: other recruiter blocked", r.status_code in (403, 404), str(r.status_code)
        )
        r = await c.patch(
            f"/api/v1/applications/{app_id}/stage",
            json={"status": "screening", "note": "Strong profile"},
            headers=rec,
        )
        check(
            "applications: advance stage", r.status_code == 200, f"{r.status_code} {r.text[:120]}"
        )
        r = await c.patch(
            f"/api/v1/applications/{app_id}/stage", json={"status": "hired"}, headers=rec
        )
        check(
            "applications: illegal transition rejected",
            r.status_code in (409, 422),
            str(r.status_code),
        )
        r = await c.post(
            f"/api/v1/applications/{app_id}/notes", json={"body": "Good Kafka depth"}, headers=rec
        )
        check("applications: add note", r.status_code == 201, str(r.status_code))
        r = await c.patch(
            f"/api/v1/applications/{app_id}/stage", json={"status": "interview"}, headers=rec
        )
        check("applications: move to interview", r.status_code == 200, str(r.status_code))
        when = (datetime.now(UTC) + timedelta(days=2)).isoformat()
        r = await c.post(
            f"/api/v1/applications/{app_id}/interviews",
            json={"scheduled_at": when, "interviewer": "Lead", "location": "Zoom"},
            headers=rec,
        )
        check(
            "applications: schedule interview",
            r.status_code == 201,
            f"{r.status_code} {r.text[:120]}",
        )
        r = await c.get(f"/api/v1/applications/{app_id}/interviews", headers=cand)
        check("applications: candidate sees interview", r.status_code == 200 and len(r.json()) == 1)

        # --- scoring (Kafka → scoring consumer) ---
        score: dict = {}

        async def scored() -> bool:
            r = await c.get(f"/api/v1/scores/{app_id}", headers=rec)
            if r.status_code == 200:
                score.update(r.json())
                return True
            return False

        await wait_for("scoring: application scored", scored, timeout=60)
        check("scoring: application scored", 0 < score["score"] <= 1, f"score={score['score']}")
        r = await c.get("/api/v1/scores", params={"job_id": job_id}, headers=rec2)
        check("scoring: other recruiter sees none", r.json().get("total", 0) == 0)

        # --- notifications (consumer + Celery email) ---
        async def notified() -> bool:
            r = await c.get("/api/v1/notifications", headers=cand)
            return r.status_code == 200 and r.json()["total"] >= 3

        await wait_for("notifications: in-app records", notified, timeout=60)
        check("notifications: in-app records", True)

        async def emailed() -> bool:
            r = await c.get(f"{mailpit}/api/v1/search", params={"query": f"to:{cand_email}"})
            return r.status_code == 200 and r.json().get("messages_count", 0) >= 1

        await wait_for("notifications: email via Celery → Mailpit", emailed, timeout=60)
        check("notifications: email via Celery → Mailpit", True)

        # --- analytics (Postgres facts + MongoDB timeline) ---
        r = await c.get("/api/v1/analytics/metrics", headers=rec)
        check("analytics: metrics", r.status_code == 200 and r.json()["total_jobs_published"] >= 1)

        async def timeline() -> bool:
            r = await c.get(f"/api/v1/analytics/timeline/{app_id}", headers=rec)
            return r.status_code == 200 and len(r.json()) >= 3

        await wait_for("analytics: MongoDB timeline", timeline, timeout=60)
        check("analytics: MongoDB timeline", True)
        r = await c.get("/api/v1/analytics/events/counts", headers=rec)
        check("analytics: event counts", r.status_code == 200 and bool(r.json()))

        # --- semantic search (Qdrant) ---
        async def job_indexed() -> bool:
            r = await c.get(
                "/api/v1/search/jobs",
                params={"q": "python kafka backend", "limit": 100},
                headers=cand,
            )
            return r.status_code == 200 and any(h["id"] == job_id for h in r.json()["results"])

        await wait_for("search: job indexed and found", job_indexed, timeout=180, every=3)
        check("search: job indexed and found", True)

        async def cand_indexed() -> bool:
            r = await c.get(
                "/api/v1/search/candidates",
                params={"q": "python kafka engineer", "limit": 100},
                headers=rec,
            )
            return r.status_code == 200 and any(h["id"] == cand_id for h in r.json()["results"])

        await wait_for("search: candidate indexed and found", cand_indexed, timeout=90, every=3)
        check("search: candidate indexed and found", True)
        r = await c.get("/api/v1/search/candidates", params={"q": "python"}, headers=cand)
        check(
            "search: candidates cannot search candidates", r.status_code == 403, str(r.status_code)
        )

        # --- AI assistant ---
        await asyncio.sleep(2)
        sync_calls = [
            ("recruiter/resume-summary", rec, {"candidate_id": cand_id}),
            ("recruiter/ranking-explanation", rec, {"job_id": job_id, "candidate_id": cand_id}),
            ("recruiter/shortlist", rec, {"job_id": job_id, "top_k": 5}),
            ("recruiter/job-description", rec, {"job_id": job_id}),
            ("candidate/fit", cand, {"job_id": job_id}),
            ("candidate/improve", cand, {"job_id": job_id}),
            ("candidate/explain-requirement", cand, {"job_id": job_id, "requirement": "Kafka"}),
        ]
        for path, hdr, body in sync_calls:
            r = await c.post(
                f"/api/v1/assistant/{path}", params={"mode": "sync"}, json=body, headers=hdr
            )
            ok = r.status_code == 200 and bool(r.json().get("answer"))
            check(f"assistant: {path}", ok, f"{r.status_code} {r.text[:160] if not ok else ''}")
        r = await c.post(
            "/api/v1/assistant/recruiter/job-description", json={"job_id": job_id}, headers=rec2
        )
        check("assistant: other recruiter blocked", r.status_code in (403, 404), str(r.status_code))
        r = await c.post(
            "/api/v1/assistant/recruiter/shortlist", json={"job_id": job_id}, headers=cand
        )
        check("assistant: candidate cannot shortlist", r.status_code == 403, str(r.status_code))

        r = await c.post(
            "/api/v1/assistant/recruiter/shortlist",
            params={"mode": "async"},
            json={"job_id": job_id},
            headers=rec,
        )
        check("assistant: async task accepted", r.status_code == 202, str(r.status_code))
        task_id = r.json()["id"]

        async def task_done() -> bool:
            t = (await c.get(f"/api/v1/assistant/tasks/{task_id}", headers=rec)).json()
            if t["status"] == "failed":
                check("assistant: async task completes", False, str(t.get("error")))
            return t["status"] == "succeeded" or t["status"] == "completed"

        await wait_for("assistant: async task completes", task_done, timeout=120)
        check("assistant: async task completes", True)

        events: list[str] = []
        async with c.stream(
            "POST",
            "/api/v1/assistant/candidate/fit",
            params={"stream": "true"},
            json={"job_id": job_id},
            headers=cand,
        ) as s:
            check("assistant: SSE stream opens", s.status_code == 200, str(s.status_code))
            async for line in s.aiter_lines():
                if line.startswith("event:"):
                    events.append(line.split(":", 1)[1].strip())
        check("assistant: SSE stream delivers events", len(events) >= 2, ",".join(events[:6]))

        r = await c.get("/api/v1/analytics/metrics", headers=rec)
        usage = r.json().get("ai_assistant_usage", {})
        check(
            "analytics: AI assistant usage recorded",
            bool(usage) and json.dumps(usage) != "{}",
            json.dumps(usage)[:160],
        )

    # --- Schema Registry ---
    async with httpx.AsyncClient(timeout=10) as raw:
        r = await raw.get(f"{registry}/subjects")
        check(
            "schema registry: contracts registered",
            r.status_code == 200 and len(r.json()) >= 10,
            f"{len(r.json()) if r.status_code == 200 else r.status_code} subjects",
        )


def main() -> None:
    p = argparse.ArgumentParser(description="SmartHire end-to-end check.")
    p.add_argument("--base-url", default="http://localhost:8080")
    p.add_argument("--mailpit", default="http://localhost:8025")
    p.add_argument("--registry", default="http://localhost:8081")
    a = p.parse_args()
    with contextlib.suppress(Fail):
        asyncio.run(run(a.base_url, a.mailpit, a.registry))
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} checks passed")
    raise SystemExit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
