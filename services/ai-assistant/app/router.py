"""AI assistant HTTP routes (prefix /api/v1/assistant).

Every capability endpoint supports three execution modes:

* default / ``?mode=sync`` — wait for the full answer (200 + JSON);
* ``?stream=true`` — Server-Sent Events: ``start``, ``delta`` (text chunks),
  then ``final`` (the same JSON as sync) or ``error``;
* ``?mode=async`` — 202 + a task; poll ``GET /assistant/tasks/{id}``.

Shortlist and JD optimization are long-running recruiter operations, so they
default to ``async`` (pass ``?mode=sync`` or ``?stream=true`` to wait).
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from smarthire_common.enums import Role
from smarthire_common.pagination import Page, PaginationParams
from smarthire_common.security import CurrentIdentity

from app.dependencies import get_service, security
from app.schemas import (
    AssistantResponse,
    CandidateJobIn,
    ExplainRequirementIn,
    JobDescriptionIn,
    RankingExplanationIn,
    ResumeSummaryIn,
    ShortlistIn,
    TaskRead,
    TaskSubmit,
)
from app.service import AssistantService, get_capability

router = APIRouter(prefix="/assistant", tags=["assistant"])

ServiceDep = Annotated[AssistantService, Depends(get_service)]
RecruiterDep = Annotated[CurrentIdentity, Depends(security.require_role(Role.RECRUITER))]
CandidateDep = Annotated[CurrentIdentity, Depends(security.require_role(Role.CANDIDATE))]
IdentityDep = Annotated[CurrentIdentity, Depends(security.get_current_identity)]
StreamQ = Annotated[bool, Query(description="Stream the answer as Server-Sent Events.")]
ModeQ = Annotated[
    Literal["sync", "async"] | None,
    Query(description="sync = wait for the answer; async = 202 + task id."),
]

_RESPONSES = {
    200: {"model": AssistantResponse, "description": "The answer (sync mode)."},
    202: {"model": TaskRead, "description": "Task accepted (async mode)."},
}


async def _dispatch(
    service: AssistantService,
    kind: str,
    body: dict,
    identity: CurrentIdentity,
    stream: bool,
    mode: str | None,
):
    cap = get_capability(kind)
    if stream:
        cap, inputs = await service.prepare_stream(kind, body, identity)
        return StreamingResponse(
            service.stream(cap, inputs, identity),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    effective = mode or ("async" if cap.default_async else "sync")
    if effective == "async":
        task = await service.submit(kind, body, identity)
        return JSONResponse(status_code=202, content=task.model_dump(mode="json"))
    return await service.run(kind, body, identity)


# --- recruiter assistant ---


@router.post("/recruiter/shortlist", responses=_RESPONSES, response_model=None)
async def shortlist(
    body: ShortlistIn, service: ServiceDep, identity: RecruiterDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Top candidate recommendations for a job (semantic search + re-rank + explanation)."""
    return await _dispatch(service, "shortlist", body.model_dump(mode="json"), identity,
                           stream, mode)


@router.post("/recruiter/resume-summary", responses=_RESPONSES, response_model=None)
async def resume_summary(
    body: ResumeSummaryIn, service: ServiceDep, identity: RecruiterDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Automatic summary of a candidate's resume/profile."""
    return await _dispatch(service, "resume_summary", body.model_dump(mode="json"), identity,
                           stream, mode)


@router.post("/recruiter/job-description", responses=_RESPONSES, response_model=None)
async def job_description(
    body: JobDescriptionIn, service: ServiceDep, identity: RecruiterDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Optimization suggestions + a rewritten job description."""
    return await _dispatch(service, "job_description", body.model_dump(mode="json"), identity,
                           stream, mode)


@router.post("/recruiter/ranking-explanation", responses=_RESPONSES, response_model=None)
async def ranking_explanation(
    body: RankingExplanationIn, service: ServiceDep, identity: RecruiterDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Why a candidate ranks where they do for a job."""
    return await _dispatch(service, "ranking_explanation", body.model_dump(mode="json"),
                           identity, stream, mode)


# --- candidate guidance assistant (always about the caller's own profile) ---


@router.post("/candidate/fit", responses=_RESPONSES, response_model=None)
async def candidate_fit(
    body: CandidateJobIn, service: ServiceDep, identity: CandidateDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Answers: 'Am I a good fit for this role?'"""
    return await _dispatch(service, "candidate_fit", body.model_dump(mode="json"), identity,
                           stream, mode)


@router.post("/candidate/improve", responses=_RESPONSES, response_model=None)
async def candidate_improve(
    body: CandidateJobIn, service: ServiceDep, identity: CandidateDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Answers: 'How should I improve my application?'"""
    return await _dispatch(service, "candidate_improve", body.model_dump(mode="json"),
                           identity, stream, mode)


@router.post("/candidate/explain-requirement", responses=_RESPONSES, response_model=None)
async def explain_requirement(
    body: ExplainRequirementIn, service: ServiceDep, identity: CandidateDep,
    stream: StreamQ = False, mode: ModeQ = None,
):
    """Answers: 'What does this requirement mean?'"""
    return await _dispatch(service, "explain_requirement", body.model_dump(mode="json"),
                           identity, stream, mode)


# --- tasks ---


@router.post("/tasks", status_code=202, response_model=TaskRead)
async def submit_task(body: TaskSubmit, service: ServiceDep, identity: IdentityDep) -> TaskRead:
    """Queue any capability as a background task (role is checked per capability)."""
    return await service.submit(body.kind, body.input, identity)


@router.get("/tasks", response_model=Page[TaskRead])
async def list_tasks(
    service: ServiceDep,
    identity: IdentityDep,
    pagination: Annotated[PaginationParams, Depends()],
) -> Page[TaskRead]:
    items, total = await service.list_tasks(
        identity, limit=pagination.limit, offset=pagination.offset
    )
    return Page[TaskRead](items=items, total=total, limit=pagination.limit,
                          offset=pagination.offset)


@router.get("/tasks/{task_id}", response_model=TaskRead)
async def get_task(task_id: uuid.UUID, service: ServiceDep, identity: IdentityDep) -> TaskRead:
    return await service.get_task(task_id, identity)
