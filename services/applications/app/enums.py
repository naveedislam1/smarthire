"""Application domain enums + state machine (owned by the applications service)."""

from enum import StrEnum

from smarthire_common.enums import PIPELINE_STAGES


class ApplicationStatus(StrEnum):
    APPLIED = "applied"
    SCREENING = "screening"
    INTERVIEW = "interview"
    OFFER = "offer"
    HIRED = "hired"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


ACTIVE_APPLICATION_STATUSES: frozenset[ApplicationStatus] = frozenset(
    {
        ApplicationStatus.APPLIED,
        ApplicationStatus.SCREENING,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.OFFER,
    }
)

TERMINAL_STATUSES: frozenset[ApplicationStatus] = frozenset(
    {ApplicationStatus.HIRED, ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN}
)


def allowed_transitions(
    current: ApplicationStatus, job_stages: list[str] | None
) -> set[ApplicationStatus]:
    """Where a recruiter may move an application next, given the job's pipeline.

    The pipeline is ``applied → <the job's hiring_stages, in order> → hired``; an
    application moves one step forward at a time, and any active application can
    be rejected. A job without stages goes straight from applied to a decision.
    """
    if current in TERMINAL_STATUSES:
        return set()
    stages = [s for s in PIPELINE_STAGES if s in (job_stages or [])]
    sequence = [ApplicationStatus.APPLIED, *(ApplicationStatus(s) for s in stages)]
    sequence.append(ApplicationStatus.HIRED)
    if current in sequence:
        nxt = sequence[sequence.index(current) + 1]
    else:
        # The job's stages changed after this application reached a stage it no
        # longer uses: continue with the next stage that comes later.
        order = [ApplicationStatus.APPLIED, *(ApplicationStatus(s) for s in PIPELINE_STAGES)]
        later = [s for s in sequence if s in order and order.index(s) > order.index(current)]
        nxt = later[0] if later else ApplicationStatus.HIRED
    return {nxt, ApplicationStatus.REJECTED}


class InterviewStatus(StrEnum):
    SCHEDULED = "scheduled"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    NO_SHOW = "no_show"
