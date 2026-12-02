"""Seed realistic test data through the gateway (real APIs, no DB shortcuts).

    uv run python scripts/seed.py [--base-url http://localhost:8080]

Creates 3 recruiters, 6 published jobs (varied skills/locations/types), 12
candidates with profiles and resumes, and applications across the pipeline
(applied / screening / interview with an interview scheduled / rejected).
Prints a JSON summary (also written to scripts/.seed-out.json) that
scripts/e2e.py and scripts/db_check.sh can use. Re-runnable: each run uses a
fresh random tag, so it only adds data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

PW = "seed-pass-12345"
JOBS = [
    (
        "Senior Backend Engineer",
        "Python FastAPI Kafka PostgreSQL microservices on AWS.",
        ["python", "fastapi", "kafka", "postgresql"],
        ["python"],
        4,
        "Remote",
        "full_time",
    ),
    (
        "Data Engineer",
        "Build Spark and Airflow pipelines; strong SQL and Python.",
        ["python", "sql", "spark", "airflow"],
        ["sql"],
        3,
        "Lahore",
        "full_time",
    ),
    (
        "Frontend Engineer",
        "React and TypeScript single-page apps with great UX.",
        ["react", "typescript", "css"],
        ["react"],
        2,
        "Remote",
        "contract",
    ),
    (
        "DevOps Engineer",
        "Kubernetes, Terraform and CI/CD on AWS.",
        ["kubernetes", "terraform", "aws", "docker"],
        ["docker"],
        3,
        "Karachi",
        "full_time",
    ),
    (
        "ML Engineer",
        "Train and serve NLP models; PyTorch, embeddings and vector search.",
        ["python", "pytorch", "nlp"],
        ["python"],
        3,
        "Remote",
        "full_time",
    ),
    (
        "QA Automation Engineer",
        "Test automation with pytest and Playwright.",
        ["python", "pytest", "playwright"],
        [],
        1,
        "Islamabad",
        "part_time",
    ),
]
SKILLSETS = [
    ["python", "fastapi", "kafka", "postgresql", "docker"],
    ["python", "sql", "spark", "airflow"],
    ["react", "typescript", "css", "javascript"],
    ["kubernetes", "terraform", "aws", "docker", "linux"],
    ["python", "pytorch", "nlp", "numpy"],
    ["python", "pytest", "playwright", "selenium"],
    ["java", "spring", "kafka", "postgresql"],
    ["go", "docker", "kubernetes"],
    ["python", "django", "postgresql", "redis"],
    ["react", "node", "typescript", "mongodb"],
    ["python", "kafka", "aws", "terraform"],
    ["sql", "tableau", "excel"],
]


async def user(c, role, tag, i):
    email = f"seed-{role}{i}-{tag}@example.com"
    r = await c.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": PW,
            "full_name": f"Seed {role.title()} {i}",
            "role": role,
        },
    )
    r.raise_for_status()
    t = (await c.post("/api/v1/auth/login", data={"username": email, "password": PW})).json()
    return r.json()["id"], email, {"Authorization": f"Bearer {t['access_token']}"}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8080")
    a = ap.parse_args()
    tag = uuid.uuid4().hex[:6]
    out: dict = {"tag": tag, "recruiters": [], "jobs": [], "candidates": [], "applications": []}
    async with httpx.AsyncClient(base_url=a.base_url, timeout=60) as c:
        recs = [await user(c, "recruiter", tag, i) for i in range(3)]
        out["recruiters"] = [{"id": r[0], "email": r[1]} for r in recs]

        for i, (title, desc, skills, mand, exp, loc, et) in enumerate(JOBS):
            rid, _, h = recs[i % 3]
            r = await c.post(
                "/api/v1/jobs",
                headers=h,
                json={
                    "title": f"{title} [{tag}]",
                    "description": desc,
                    "required_skills": skills,
                    "mandatory_skills": mand,
                    "min_experience_years": exp,
                    "location": loc,
                    "employment_type": et,
                },
            )
            r.raise_for_status()
            jid = r.json()["id"]
            (await c.post(f"/api/v1/jobs/{jid}/publish", headers=h)).raise_for_status()
            out["jobs"].append({"id": jid, "title": title, "recruiter": rid, "skills": skills})

        for i, skills in enumerate(SKILLSETS):
            cid, email, h = await user(c, "candidate", tag, i)
            (
                await c.post(
                    "/api/v1/candidates",
                    headers=h,
                    json={"email": email, "full_name": f"Seed Candidate {i}"},
                )
            ).raise_for_status()
            (
                await c.put(
                    f"/api/v1/candidates/{cid}/profile",
                    headers=h,
                    json={
                        "headline": f"{skills[0].title()} engineer",
                        "skills": skills,
                        "experience_years": 1 + (i * 3) % 9,
                    },
                )
            ).raise_for_status()
            resume = (
                f"Seed Candidate {i}\n{1 + (i * 3) % 9} years of experience.\n"
                f"Skills: {', '.join(skills)}.\n"
            ).encode()
            (
                await c.put(
                    f"/api/v1/candidates/{cid}/resume",
                    headers=h,
                    files={"file": ("resume.txt", resume, "text/plain")},
                )
            ).raise_for_status()
            out["candidates"].append({"id": cid, "email": email, "skills": skills})
            out.setdefault("_h", {})[cid] = h

        # wait for jobs to be ready and read-models to catch up
        for j in out["jobs"]:
            h = recs[[r[0] for r in recs].index(j["recruiter"])][2]
            for _ in range(120):
                if (await c.get(f"/api/v1/jobs/{j['id']}", headers=h)).json()["status"] == "ready":
                    break
                await asyncio.sleep(1)
            else:
                raise SystemExit(f"job {j['id']} never became ready")
        await asyncio.sleep(5)

        # each candidate applies to up to 3 jobs; eligibility rejections (422/409) are expected
        codes: dict[int, int] = {}
        for ci, cand in enumerate(out["candidates"]):
            for j in [out["jobs"][(ci + k) % len(out["jobs"])] for k in range(3)]:
                r = await c.post(
                    "/api/v1/applications",
                    headers=out["_h"][cand["id"]],
                    json={"job_id": j["id"], "candidate_id": cand["id"]},
                )
                codes[r.status_code] = codes.get(r.status_code, 0) + 1
                if r.status_code == 201:
                    out["applications"].append(
                        {
                            "id": r.json()["id"],
                            "job_id": j["id"],
                            "candidate_id": cand["id"],
                            "recruiter": j["recruiter"],
                        }
                    )
        out["apply_status_codes"] = codes

        # move some through the pipeline as the owning recruiter
        hdr = {r[0]: r[2] for r in recs}
        for n, ap_ in enumerate(out["applications"]):
            h = hdr[ap_["recruiter"]]
            if n % 4 == 0:
                continue  # stays applied
            await c.patch(
                f"/api/v1/applications/{ap_['id']}/stage",
                headers=h,
                json={"status": "screening", "note": "Seeded screening"},
            )
            if n % 4 == 1:
                continue
            if n % 4 == 3:
                await c.patch(
                    f"/api/v1/applications/{ap_['id']}/stage",
                    headers=h,
                    json={"status": "rejected", "note": "Seeded: not a fit"},
                )
                continue
            await c.patch(
                f"/api/v1/applications/{ap_['id']}/stage", headers=h, json={"status": "interview"}
            )
            await c.post(
                f"/api/v1/applications/{ap_['id']}/notes",
                headers=h,
                json={"body": "Seeded note: solid technical background"},
            )
            await c.post(
                f"/api/v1/applications/{ap_['id']}/interviews",
                headers=h,
                json={
                    "scheduled_at": (datetime.now(UTC) + timedelta(days=3)).isoformat(),
                    "interviewer": "Seed Lead",
                    "location": "Zoom",
                },
            )
    out.pop("_h", None)
    Path(__file__).with_name(".seed-out.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in out.items()}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
