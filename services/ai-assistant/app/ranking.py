"""Deterministic candidate/job matching used to re-rank semantic hits.

The LLM explains rankings; it does not compute them. Scores come from this
module so they are reproducible, auditable and identical in offline mode:

    score = 0.45 * skills_match + 0.35 * semantic_similarity + 0.20 * eligible

* ``skills_match`` — share of the job's required skills the candidate has
  (case-insensitive; falls back to mandatory skills / keywords when a job lists
  no required skills).
* ``semantic_similarity`` — cosine similarity from the Qdrant search (0 when the
  candidate was not a semantic hit or retrieval is unavailable).
* ``eligible`` — has every mandatory skill and meets the minimum experience.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.models import CandidateDoc, JobDoc

W_SKILLS = 0.45
W_SEMANTIC = 0.35
W_ELIGIBLE = 0.20


@dataclass
class Match:
    candidate_id: str
    full_name: str | None
    headline: str | None
    experience_years: int | None
    matched_skills: list[str]
    missing_skills: list[str]
    missing_mandatory: list[str]
    skills_match: float
    semantic_similarity: float
    meets_experience: bool
    eligible: bool
    score: float

    def to_dict(self) -> dict:
        return asdict(self)


def _norm(values: list[str] | None) -> dict[str, str]:
    """lower-cased -> original spelling (first occurrence wins)."""
    out: dict[str, str] = {}
    for v in values or []:
        key = v.strip().lower()
        if key and key not in out:
            out[key] = v.strip()
    return out


def job_skill_targets(job: JobDoc) -> dict[str, str]:
    return _norm(job.required_skills) or _norm(job.mandatory_skills) or _norm(
        job.extracted_keywords
    )


def match(job: JobDoc, cand: CandidateDoc, semantic: float = 0.0) -> Match:
    targets = job_skill_targets(job)
    have = _norm(cand.skills)
    matched = [targets[k] for k in targets if k in have]
    missing = [targets[k] for k in targets if k not in have]
    mandatory = _norm(job.mandatory_skills)
    missing_mandatory = [mandatory[k] for k in mandatory if k not in have]
    skills_match = len(matched) / len(targets) if targets else 0.0
    meets_exp = job.min_experience_years is None or (cand.experience_years or 0) >= (
        job.min_experience_years
    )
    eligible = meets_exp and not missing_mandatory
    semantic = max(0.0, min(1.0, semantic))
    score = W_SKILLS * skills_match + W_SEMANTIC * semantic + W_ELIGIBLE * float(eligible)
    return Match(
        candidate_id=str(cand.id),
        full_name=cand.full_name,
        headline=cand.headline,
        experience_years=cand.experience_years,
        matched_skills=matched,
        missing_skills=missing,
        missing_mandatory=missing_mandatory,
        skills_match=round(skills_match, 4),
        semantic_similarity=round(semantic, 4),
        meets_experience=meets_exp,
        eligible=eligible,
        score=round(score, 4),
    )


def rank(
    job: JobDoc, candidates: list[CandidateDoc], semantic: dict[str, float], top_k: int
) -> list[Match]:
    matches = [match(job, c, semantic.get(str(c.id), 0.0)) for c in candidates]
    matches.sort(key=lambda m: (-m.score, -m.skills_match, m.candidate_id))
    return matches[:top_k]


def job_query_text(job: JobDoc) -> str:
    """Text embedded to find candidates for a job (mirrors the search index text)."""
    parts = [job.title or "", *job.required_skills, *job.extracted_keywords]
    if job.description:
        parts.append(job.description[:2000])
    return " ".join(p for p in parts if p).strip()
