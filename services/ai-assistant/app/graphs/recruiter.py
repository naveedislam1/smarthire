"""Recruiter assistant graphs: shortlist, resume summary, JD optimization, ranking explanation."""

from __future__ import annotations

import uuid
from typing import Any

from smarthire_common.exceptions import NotFoundError

from app.config import settings
from app.graphs.base import (
    UNTRUSTED_DATA_NOTE,
    AssistantState,
    GraphDeps,
    build_graph,
    bullet,
    candidate_brief,
    job_brief,
    to_json,
)
from app.models import CandidateDoc, JobDoc
from app.ranking import job_query_text, match, rank

RECRUITER_SYSTEM = (
    "You are SmartHire's recruiting assistant. You help recruiters evaluate candidates "
    "fairly and efficiently. Base every statement on the supplied data; when information "
    "is missing, say so rather than guessing. Never infer or comment on protected "
    "characteristics (age, gender, ethnicity, religion, disability, etc.). Scores are "
    "computed by the platform and are given to you: explain them, do not change them. "
    "Answer in concise Markdown. " + UNTRUSTED_DATA_NOTE
)


async def load_job(deps: GraphDeps, job_id: Any) -> JobDoc:
    job = await deps.read.job(uuid.UUID(str(job_id)))
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    return job


async def load_candidate(deps: GraphDeps, candidate_id: Any) -> CandidateDoc:
    cand = await deps.read.candidate(uuid.UUID(str(candidate_id)))
    if cand is None:
        raise NotFoundError(f"Candidate {candidate_id} not found.")
    return cand


# --- shortlist -------------------------------------------------------------


async def shortlist_retrieve(state: AssistantState, deps: GraphDeps) -> dict:
    inputs = state["inputs"]
    job = await load_job(deps, inputs["job_id"])
    top_k = int(inputs.get("top_k") or 5)
    semantic = await deps.retriever.search(job_query_text(job), settings.shortlist_pool_size)
    pool_ids = {uuid.UUID(cid) for cid in semantic}
    pool_ids.update(await deps.read.applicant_ids(job.id))
    candidates = await deps.read.candidates(list(pool_ids))
    if not semantic:  # retrieval unavailable / empty index → skills match over the read-model
        known = {c.id for c in candidates}
        candidates += [c for c in await deps.read.any_candidates() if c.id not in known]
    ranked = rank(job, candidates, semantic, top_k)
    return {
        "data": {
            "job": job_brief(job),
            "ranked": [m.to_dict() for m in ranked],
            "semantic_retrieval": bool(semantic),
            "pool_size": len(candidates),
        }
    }


async def shortlist_context(state: AssistantState, deps: GraphDeps) -> dict:
    data = state["data"]
    job, ranked = data["job"], data["ranked"]
    prompt = (
        f"<job>\n{to_json(job)}\n</job>\n\n"
        f"<candidates>\n{to_json(ranked)}\n</candidates>\n\n"
        "These candidates are the platform's top matches for the job, already ranked by "
        "score (0.45 x skills match + 0.35 x semantic similarity + 0.20 x eligibility). "
        "For each candidate, in the given order, write 2-3 sentences on why they fit, "
        "the main gaps, and one question to ask in a screening call. End with a one-paragraph "
        "recommendation of whom to contact first."
    )
    if not ranked:
        offline = f"No candidates are available to shortlist for **{job['title']}** yet."
    else:
        lines = [f"Top {len(ranked)} candidates for **{job['title']}**:"]
        for i, m in enumerate(ranked, 1):
            lines.append(
                f"{i}. {m['full_name'] or m['candidate_id']} — score {m['score']:.2f} "
                f"(skills {m['skills_match']:.0%}, semantic {m['semantic_similarity']:.2f}, "
                f"{'eligible' if m['eligible'] else 'not eligible'}). "
                f"Matched: {bullet(m['matched_skills'])}. Missing: {bullet(m['missing_skills'])}."
            )
        offline = "\n".join(lines)
    return {
        "system": RECRUITER_SYSTEM,
        "prompt": prompt,
        "offline_answer": offline,
        "effort": "medium",
    }


# --- resume summary --------------------------------------------------------


async def summary_retrieve(state: AssistantState, deps: GraphDeps) -> dict:
    cand = await load_candidate(deps, state["inputs"]["candidate_id"])
    return {"data": {"candidate": candidate_brief(cand)}}


async def summary_context(state: AssistantState, deps: GraphDeps) -> dict:
    cand = state["data"]["candidate"]
    prompt = (
        f"<candidate>\n{to_json(cand)}\n</candidate>\n\n"
        "Write a recruiter-facing summary of this candidate: a one-line headline, "
        "3-6 bullet points on experience and strengths, key skills, and notable gaps or "
        "open questions. Use the resume text when present, otherwise the profile."
    )
    resume = (cand.get("resume_text") or "").strip()
    resume = resume[:300] + "…" if len(resume) > 300 else resume
    years = cand["experience_years"]
    offline = "\n".join(
        [
            f"**{cand['full_name'] or 'Candidate'}** — {cand['headline'] or 'no headline'}",
            f"- Experience: {f'{years} years' if years is not None else 'not stated'}",
            f"- Skills: {bullet(cand['skills'])}",
            f"- Bio: {cand['bio'] or 'not provided'}",
            f"- Resume: {resume or 'not uploaded'}",
        ]
    )
    return {
        "system": RECRUITER_SYSTEM,
        "prompt": prompt,
        "offline_answer": offline,
        "effort": "medium",
    }


# --- job description optimization -----------------------------------------


async def jd_retrieve(state: AssistantState, deps: GraphDeps) -> dict:
    job = await load_job(deps, state["inputs"]["job_id"])
    return {"data": {"job": job_brief(job)}}


def _jd_findings(job: dict) -> list[str]:
    findings = []
    desc = job.get("description") or ""
    if len(desc) < 300:
        findings.append("The description is short; add responsibilities, team and impact.")
    if not job["required_skills"]:
        findings.append("No required skills are listed; candidates cannot self-assess.")
    if not job["mandatory_skills"]:
        findings.append("Mark the truly mandatory skills so eligibility is explicit.")
    if job["min_experience_years"] is None:
        findings.append("State the minimum years of experience (or say it is flexible).")
    if len(job["required_skills"]) > 12:
        findings.append("The skills list is long; separate must-haves from nice-to-haves.")
    return findings or ["The posting covers the essentials; tighten wording for clarity."]


async def jd_context(state: AssistantState, deps: GraphDeps) -> dict:
    job = state["data"]["job"]
    prompt = (
        f"<job>\n{to_json(job)}\n</job>\n\n"
        "Review this job posting. First list concrete optimization suggestions (clarity, "
        "inclusive language, must-have vs nice-to-have skills, realistic requirements, "
        "missing information). Then provide a complete rewritten job description under a "
        "'## Rewritten job description' heading. Do not invent salary, benefits or company "
        "facts that are not in the data; use [placeholders] instead."
    )
    findings = _jd_findings(job)
    offline = "\n".join(
        ["## Suggestions", *[f"- {f}" for f in findings], "", "## Rewritten job description",
         f"**{job['title']}**", "",
         (job.get("description") or "[Describe the role, team and impact here.]"), "",
         f"**Required skills:** {bullet(job['required_skills'], '[list skills]')}",
         f"**Must-haves:** {bullet(job['mandatory_skills'], '[list must-haves]')}",
         "**Experience:** "
         + (f"{job['min_experience_years']}+ years" if job["min_experience_years"] is not None
            else "[minimum years]")]
    )
    return {
        "system": RECRUITER_SYSTEM,
        "prompt": prompt,
        "offline_answer": offline,
        "effort": "medium",
    }


# --- ranking explanation ---------------------------------------------------


async def explain_retrieve(state: AssistantState, deps: GraphDeps) -> dict:
    inputs = state["inputs"]
    job = await load_job(deps, inputs["job_id"])
    cand = await load_candidate(deps, inputs["candidate_id"])
    semantic = await deps.retriever.search(job_query_text(job), settings.shortlist_pool_size)
    m = match(job, cand, semantic.get(str(cand.id), 0.0))
    score = await deps.read.score(job.id, cand.id)
    return {
        "data": {
            "job": job_brief(job),
            "candidate": candidate_brief(cand),
            "match": m.to_dict(),
            "application_score": (
                {"score": score.score, "matched_skills": score.matched_skills} if score else None
            ),
        }
    }


async def explain_context(state: AssistantState, deps: GraphDeps) -> dict:
    d = state["data"]
    m, score = d["match"], d["application_score"]
    prompt = (
        f"<job>\n{to_json(d['job'])}\n</job>\n\n"
        f"<candidate>\n{to_json(d['candidate'])}\n</candidate>\n\n"
        f"<score>\n{to_json({'match': m, 'application_score': score})}\n</score>\n\n"
        "Explain to the recruiter why this candidate received this ranking score for the job: "
        "walk through each score component, cite the evidence from the profile/resume, and "
        "say what would most change the ranking."
    )
    offline = (
        f"{m['full_name'] or m['candidate_id']} scores {m['score']:.2f}: skills match "
        f"{m['skills_match']:.0%} (matched {bullet(m['matched_skills'])}; missing "
        f"{bullet(m['missing_skills'])}), semantic similarity {m['semantic_similarity']:.2f}, "
        f"{'eligible' if m['eligible'] else 'not eligible'}"
        + (f" (missing mandatory: {bullet(m['missing_mandatory'])})" if m["missing_mandatory"]
           else "")
        + ("" if m["meets_experience"] else "; below the minimum experience")
        + "."
    )
    return {
        "system": RECRUITER_SYSTEM,
        "prompt": prompt,
        "offline_answer": offline,
        "effort": "medium",
    }


shortlist_graph = build_graph("shortlist", shortlist_retrieve, shortlist_context)
resume_summary_graph = build_graph("resume_summary", summary_retrieve, summary_context)
job_description_graph = build_graph("job_description", jd_retrieve, jd_context)
ranking_explanation_graph = build_graph("ranking_explanation", explain_retrieve, explain_context)
