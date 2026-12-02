"""Candidate guidance graphs: fit check, application improvement, requirement explainer.

The candidate is always the caller (``deps.user_id``): a candidate can only ever
be advised on their own profile, and only for jobs that are publicly visible.
"""

from __future__ import annotations

import uuid

from smarthire_common.exceptions import NotFoundError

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
from app.ranking import match

# Jobs a candidate may see (drafts and failed jobs are recruiter-only).
CANDIDATE_VISIBLE_STATUSES = {"published", "processing", "ready"}

CANDIDATE_SYSTEM = (
    "You are SmartHire's career guidance assistant, talking directly to a job seeker about "
    "one specific job. Be encouraging but honest, specific to this job and this candidate's "
    "profile, and practical. Do not promise outcomes and do not reveal how other candidates "
    "scored. If the profile is missing information, tell the candidate what to add. Answer in "
    "concise Markdown addressed to the candidate as 'you'. " + UNTRUSTED_DATA_NOTE
)


async def load_visible_job(deps: GraphDeps, job_id) -> JobDoc:
    job = await deps.read.job(uuid.UUID(str(job_id)))
    if job is None or job.status not in CANDIDATE_VISIBLE_STATUSES:
        raise NotFoundError(f"Job {job_id} not found.")
    return job


async def load_self(deps: GraphDeps) -> CandidateDoc:
    cand = await deps.read.candidate(deps.user_id)
    # No profile yet → advise on an empty profile rather than failing.
    return cand or CandidateDoc(id=deps.user_id, skills=[])


async def _retrieve(state: AssistantState, deps: GraphDeps) -> dict:
    job = await load_visible_job(deps, state["inputs"]["job_id"])
    me = await load_self(deps)
    m = match(job, me)
    return {
        "data": {
            "job": job_brief(job),
            "candidate": candidate_brief(me),
            "match": m.to_dict(),
            "requirement": state["inputs"].get("requirement"),
        }
    }


def _blocks(d: dict) -> str:
    match_view = {k: d["match"][k] for k in (
        "matched_skills", "missing_skills", "missing_mandatory", "skills_match",
        "meets_experience", "eligible")}
    return (
        f"<job>\n{to_json(d['job'])}\n</job>\n\n"
        f"<candidate>\n{to_json(d['candidate'])}\n</candidate>\n\n"
        f"<score>\n{to_json(match_view)}\n</score>\n\n"
    )


async def fit_context(state: AssistantState, deps: GraphDeps) -> dict:
    d = state["data"]
    m = d["match"]
    prompt = _blocks(d) + (
        "The candidate asks: \"Am I a good fit for this role?\" Give a clear verdict "
        "(strong / partial / weak fit) with the reasons, the strengths that match, and the "
        "gaps that matter most."
    )
    verdict = "strong" if m["eligible"] and m["skills_match"] >= 0.7 else (
        "partial" if m["skills_match"] >= 0.4 else "weak")
    offline = (
        f"**Fit: {verdict}.** You match {m['skills_match']:.0%} of the skills for "
        f"{d['job']['title']} ({bullet(m['matched_skills'])}). Missing: "
        f"{bullet(m['missing_skills'])}."
        + (f" Mandatory skills you have not listed: {bullet(m['missing_mandatory'])}."
           if m["missing_mandatory"] else "")
        + ("" if m["meets_experience"] else
           f" The role asks for {d['job']['min_experience_years']}+ years of experience.")
    )
    return {"system": CANDIDATE_SYSTEM, "prompt": prompt, "offline_answer": offline,
            "effort": "low", "max_tokens": 8000}


async def improve_context(state: AssistantState, deps: GraphDeps) -> dict:
    d = state["data"]
    m = d["match"]
    prompt = _blocks(d) + (
        "The candidate asks: \"How should I improve my application for this role?\" Give "
        "up to 6 prioritized, concrete actions (profile headline/bio, skills to evidence, "
        "resume changes, learning to start), each tied to something in the job."
    )
    tips = []
    if m["missing_mandatory"]:
        tips.append(f"Evidence the mandatory skills: {bullet(m['missing_mandatory'])}.")
    if m["missing_skills"]:
        tips.append(f"Add projects or experience showing: {bullet(m['missing_skills'])}.")
    if not d["candidate"].get("headline"):
        tips.append(f"Add a headline that targets the {d['job']['title']} role.")
    if not d["candidate"].get("resume_text"):
        tips.append("Upload your resume so recruiters can see your full experience.")
    if not tips:
        tips.append("Your profile covers the listed skills; quantify your impact in your bio.")
    offline = "\n".join(f"{i}. {t}" for i, t in enumerate(tips, 1))
    return {"system": CANDIDATE_SYSTEM, "prompt": prompt, "offline_answer": offline,
            "effort": "low", "max_tokens": 8000}


async def requirement_context(state: AssistantState, deps: GraphDeps) -> dict:
    d = state["data"]
    requirement = (d.get("requirement") or "").strip()
    prompt = _blocks(d) + (
        f"<question>\n{requirement}\n</question>\n\n"
        "The candidate asks what the requirement in <question> means for this job. Explain it "
        "in plain language, what evidence of it a recruiter would look for, and whether their "
        "profile already shows it."
    )
    have = {s.lower() for s in d["candidate"]["skills"]}
    offline = (
        f"\"{requirement}\" is a requirement of {d['job']['title']}. "
        + ("Your profile lists it." if requirement.lower() in have else
           "Your profile does not list it yet; add concrete examples if you have them.")
        + f" Related skills for this role: {bullet(d['job']['required_skills'])}."
    )
    return {"system": CANDIDATE_SYSTEM, "prompt": prompt, "offline_answer": offline,
            "effort": "low", "max_tokens": 8000}


candidate_fit_graph = build_graph("candidate_fit", _retrieve, fit_context)
candidate_improve_graph = build_graph("candidate_improve", _retrieve, improve_context)
explain_requirement_graph = build_graph("explain_requirement", _retrieve, requirement_context)
