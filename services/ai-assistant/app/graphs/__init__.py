"""Capability registry: one LangGraph graph per assistant capability."""

from dataclasses import dataclass

from pydantic import BaseModel
from smarthire_common.enums import Role

from app.graphs.candidate import (
    candidate_fit_graph,
    candidate_improve_graph,
    explain_requirement_graph,
)
from app.graphs.recruiter import (
    job_description_graph,
    ranking_explanation_graph,
    resume_summary_graph,
    shortlist_graph,
)
from app.schemas import (
    CandidateJobIn,
    ExplainRequirementIn,
    JobDescriptionIn,
    RankingExplanationIn,
    ResumeSummaryIn,
    ShortlistIn,
)


@dataclass(frozen=True)
class Capability:
    kind: str
    role: Role
    input_model: type[BaseModel]
    graph: object
    # Long-running recruiter operations run as background tasks by default.
    default_async: bool = False


CAPABILITIES: dict[str, Capability] = {
    c.kind: c
    for c in (
        Capability("shortlist", Role.RECRUITER, ShortlistIn, shortlist_graph, True),
        Capability("resume_summary", Role.RECRUITER, ResumeSummaryIn, resume_summary_graph),
        Capability("job_description", Role.RECRUITER, JobDescriptionIn, job_description_graph,
                   True),
        Capability("ranking_explanation", Role.RECRUITER, RankingExplanationIn,
                   ranking_explanation_graph),
        Capability("candidate_fit", Role.CANDIDATE, CandidateJobIn, candidate_fit_graph),
        Capability("candidate_improve", Role.CANDIDATE, CandidateJobIn, candidate_improve_graph),
        Capability("explain_requirement", Role.CANDIDATE, ExplainRequirementIn,
                   explain_requirement_graph),
    )
}

__all__ = ["CAPABILITIES", "Capability"]
