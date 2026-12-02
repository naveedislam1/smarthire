"""Each capability graph runs retrieve → build_context → generate with the OfflineProvider."""

import uuid

import pytest
from app.graphs import CAPABILITIES
from app.graphs.base import GraphDeps
from app.llm import OfflineProvider
from app.ranking import match, rank
from smarthire_common.enums import Role
from smarthire_common.exceptions import NotFoundError

from tests.conftest import FakeRetriever, seed_candidate, seed_job, seed_score


async def _run(factory, kind, inputs, *, user_id=None, role=Role.RECRUITER, retriever=None):
    async with factory() as session:
        deps = GraphDeps(
            session=session,
            provider=OfflineProvider(),
            retriever=retriever or FakeRetriever(),
            user_id=user_id or uuid.uuid4(),
            role=role,
        )
        return await CAPABILITIES[kind].graph.ainvoke(
            {"kind": kind, "inputs": inputs}, context=deps
        )


async def test_shortlist_reranks_semantic_hits_and_applicants(factory) -> None:
    job = await seed_job(factory)
    strong = await seed_candidate(factory, full_name="Strong", skills=["Python", "FastAPI",
                                                                       "PostgreSQL"])
    weak = await seed_candidate(factory, full_name="Weak", skills=["Java"], experience_years=1)
    applicant = await seed_candidate(factory, full_name="Applicant", skills=["python"])
    await seed_candidate(factory, full_name="Unrelated", skills=["Python"])  # not in pool
    await seed_score(factory, job.id, applicant.id)

    retriever = FakeRetriever()
    retriever.hits = {str(weak.id): 0.95, str(strong.id): 0.6}
    state = await _run(factory, "shortlist", {"job_id": str(job.id), "top_k": 5},
                       retriever=retriever)

    ranked = state["data"]["ranked"]
    names = [m["full_name"] for m in ranked]
    # Pool = semantic hits + applicants; skills/eligibility outweigh raw similarity.
    assert names == ["Strong", "Applicant", "Weak"]
    assert ranked[0]["eligible"] is True and ranked[2]["eligible"] is False
    assert state["data"]["semantic_retrieval"] is True
    assert "Backend Engineer" in retriever.queries[0]
    assert state["answer"].startswith("Top 3 candidates")
    assert state["model"] == "offline-rules-v1"
    assert state["output_tokens"] > 0


async def test_shortlist_falls_back_to_read_models_without_semantic_hits(factory) -> None:
    job = await seed_job(factory)
    await seed_candidate(factory, full_name="Only", skills=["python"])
    state = await _run(factory, "shortlist", {"job_id": str(job.id), "top_k": 3})
    assert state["data"]["semantic_retrieval"] is False
    assert [m["full_name"] for m in state["data"]["ranked"]] == ["Only"]


async def test_resume_summary_uses_resume(factory) -> None:
    cand = await seed_candidate(factory)
    state = await _run(factory, "resume_summary", {"candidate_id": str(cand.id)})
    assert "Ada Lovelace" in state["answer"]
    assert "Python services" in state["answer"]
    assert "<candidate>" in state["prompt"]


async def test_job_description_suggestions(factory) -> None:
    job = await seed_job(factory, description="Short.", min_experience_years=None)
    state = await _run(factory, "job_description", {"job_id": str(job.id)})
    assert "## Suggestions" in state["answer"]
    assert "minimum years" in state["answer"]
    assert state["effort"] == "medium"


async def test_ranking_explanation_includes_components(factory) -> None:
    job = await seed_job(factory)
    cand = await seed_candidate(factory)
    await seed_score(factory, job.id, cand.id, 0.67)
    state = await _run(factory, "ranking_explanation",
                       {"job_id": str(job.id), "candidate_id": str(cand.id)})
    assert state["data"]["application_score"]["score"] == 0.67
    assert "skills match 67%" in state["answer"]
    assert "PostgreSQL" in state["answer"]  # the missing skill


async def test_candidate_fit_is_about_the_caller(factory) -> None:
    job = await seed_job(factory)
    me = await seed_candidate(factory, skills=["Python", "FastAPI", "PostgreSQL"])
    state = await _run(factory, "candidate_fit", {"job_id": str(job.id)},
                       user_id=me.id, role=Role.CANDIDATE)
    assert state["data"]["candidate"]["id"] == str(me.id)
    assert state["answer"].startswith("**Fit: strong.**")
    assert state["effort"] == "low"


async def test_candidate_without_profile_gets_guidance(factory) -> None:
    job = await seed_job(factory)
    state = await _run(factory, "candidate_improve", {"job_id": str(job.id)},
                       role=Role.CANDIDATE)
    assert "Upload your resume" in state["answer"]


async def test_explain_requirement(factory) -> None:
    job = await seed_job(factory)
    me = await seed_candidate(factory)
    state = await _run(factory, "explain_requirement",
                       {"job_id": str(job.id), "requirement": "PostgreSQL"},
                       user_id=me.id, role=Role.CANDIDATE)
    assert "<question>\nPostgreSQL\n</question>" in state["prompt"]
    assert "does not list it yet" in state["answer"]


async def test_candidate_cannot_see_draft_job(factory) -> None:
    job = await seed_job(factory, status="draft")
    with pytest.raises(NotFoundError):
        await _run(factory, "candidate_fit", {"job_id": str(job.id)}, role=Role.CANDIDATE)


def test_match_scoring_weights() -> None:
    from app.models import CandidateDoc, JobDoc

    job = JobDoc(id=uuid.uuid4(), title="x", required_skills=["A", "B"], mandatory_skills=["A"],
                 extracted_keywords=[], min_experience_years=None)
    full = CandidateDoc(id=uuid.uuid4(), skills=["a", "b"], experience_years=None)
    half = CandidateDoc(id=uuid.uuid4(), skills=["b"], experience_years=None)
    m_full = match(job, full, 1.0)
    m_half = match(job, half, 0.0)
    assert m_full.score == pytest.approx(1.0)
    assert m_half.score == pytest.approx(0.225)  # 0.45*0.5, not eligible (missing A)
    assert m_half.missing_mandatory == ["A"]
    assert [m.candidate_id for m in rank(job, [half, full], {}, 1)] == [str(full.id)]
