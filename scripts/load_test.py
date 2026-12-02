"""Load test: many candidates applying to one job at once, through the gateway.

    uv run python scripts/load_test.py --candidates 200 --concurrency 50

What it does:

1. registers a recruiter, creates and publishes a job, waits until the
   publishing workflow has made it ``ready``;
2. registers ``--candidates`` candidate users (each with a profile listing a few
   skills), ``--concurrency`` at a time;
3. has every candidate apply to the job concurrently, and measures each request;
4. waits for the scoring pipeline (Kafka → scoring → outbox) to score every
   application, which measures end-to-end event lag.

It prints throughput, p50/p95/p99 latency and the status codes seen. 429s mean the
gateway's rate limiter did its job; raise ``RATE_LIMIT_PER_MINUTE`` on the gateway
(or point ``--base-url`` straight at a service) to test raw capacity.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
import uuid
from collections import Counter

import httpx

PASSWORD = "load-test-pass-123"
SKILLS = ["python", "kafka", "postgresql", "docker", "aws", "go", "react", "sql"]


class Stats:
    def __init__(self) -> None:
        self.latencies: list[float] = []
        self.codes: Counter[int] = Counter()

    def record(self, started: float, resp: httpx.Response) -> None:
        self.latencies.append(time.perf_counter() - started)
        self.codes[resp.status_code] += 1

    def report(self, name: str, wall: float) -> None:
        lat = sorted(self.latencies)
        if not lat:
            print(f"{name}: no requests")
            return

        def pct(p: float) -> float:
            return lat[min(len(lat) - 1, int(p * len(lat)))] * 1000

        print(
            f"{name}: {len(lat)} requests in {wall:.2f}s "
            f"({len(lat) / wall:.1f} req/s) | p50 {pct(0.50):.0f} ms, "
            f"p95 {pct(0.95):.0f} ms, p99 {pct(0.99):.0f} ms, "
            f"mean {statistics.mean(lat) * 1000:.0f} ms | codes {dict(self.codes)}"
        )


async def register_and_login(client: httpx.AsyncClient, role: str, stats: Stats | None = None):
    email = f"load-{role}-{uuid.uuid4().hex[:10]}@example.com"
    started = time.perf_counter()
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "full_name": f"Load {role}", "role": role},
    )
    if stats:
        stats.record(started, resp)
    resp.raise_for_status()
    user_id = resp.json()["id"]
    token = (
        await client.post(
            "/api/v1/auth/login", data={"username": email, "password": PASSWORD}
        )
    ).json()["access_token"]
    return user_id, email, {"Authorization": f"Bearer {token}"}


async def setup_job(client: httpx.AsyncClient, timeout: float) -> tuple[str, dict[str, str]]:
    _, _, headers = await register_and_login(client, "recruiter")
    job = await client.post(
        "/api/v1/jobs",
        json={
            "title": "Load-test Backend Engineer",
            "description": "Python, Kafka and PostgreSQL services on AWS.",
            "required_skills": ["python", "kafka", "postgresql", "aws"],
        },
        headers=headers,
    )
    job.raise_for_status()
    job_id = job.json()["id"]
    (await client.post(f"/api/v1/jobs/{job_id}/publish", headers=headers)).raise_for_status()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()["status"]
        if status in ("ready", "published"):
            return job_id, headers
        if status == "failed":
            raise SystemExit("Job publishing workflow failed")
        await asyncio.sleep(1)
    raise SystemExit("Job did not become ready in time (is the jobs worker running?)")


async def make_candidate(client: httpx.AsyncClient, i: int, stats: Stats):
    user_id, email, headers = await register_and_login(client, "candidate", stats)
    await client.post(
        "/api/v1/candidates", json={"email": email, "full_name": f"Candidate {i}"},
        headers=headers,
    )
    await client.put(
        f"/api/v1/candidates/{user_id}/profile",
        json={"skills": SKILLS[i % 4 : i % 4 + 4], "experience_years": i % 10},
        headers=headers,
    )
    return user_id, headers


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://localhost:8080")
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=25)
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args()

    limits = httpx.Limits(max_connections=args.concurrency * 2)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30, limits=limits) as client:
        job_id, recruiter = await setup_job(client, args.timeout)
        print(f"Job {job_id} is ready")
        gate = asyncio.Semaphore(args.concurrency)

        async def bounded(coro):
            async with gate:
                return await coro

        reg = Stats()
        t0 = time.perf_counter()
        candidates = await asyncio.gather(
            *(bounded(make_candidate(client, i, reg)) for i in range(args.candidates))
        )
        reg.report("register", time.perf_counter() - t0)
        await asyncio.sleep(3)  # let candidate.upserted reach the read-models

        apply_stats = Stats()
        app_ids: list[str] = []

        async def apply(cand_id: str, headers: dict[str, str]) -> None:
            started = time.perf_counter()
            resp = await client.post(
                "/api/v1/applications",
                json={"job_id": job_id, "candidate_id": cand_id},
                headers=headers,
            )
            apply_stats.record(started, resp)
            if resp.status_code == 201:
                app_ids.append(resp.json()["id"])

        t0 = time.perf_counter()
        await asyncio.gather(*(bounded(apply(c, h)) for c, h in candidates))
        apply_stats.report("apply", time.perf_counter() - t0)

        # End-to-end: every application scored by the async pipeline (as the
        # job's owner — recruiters only see scores for their own jobs).
        t0 = time.perf_counter()
        scored = 0
        while time.perf_counter() - t0 < args.timeout:
            page = await client.get(
                "/api/v1/scores", params={"job_id": job_id, "limit": 1}, headers=recruiter
            )
            scored = page.json().get("total", 0) if page.status_code == 200 else scored
            if scored >= len(app_ids):
                break
            await asyncio.sleep(0.5)
        print(
            f"scoring: {scored}/{len(app_ids)} applications scored "
            f"{time.perf_counter() - t0:.1f}s after the last apply"
        )


if __name__ == "__main__":
    asyncio.run(main())
