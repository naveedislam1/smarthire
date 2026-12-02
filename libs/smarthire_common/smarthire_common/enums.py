"""Cross-cutting enumerations shared across services."""

from enum import StrEnum


class Role(StrEnum):
    """Access-control roles carried in the JWT and enforced by every service."""

    RECRUITER = "recruiter"
    CANDIDATE = "candidate"


# Optional stages a job's hiring pipeline can use, in their fixed order. Every
# application starts at "applied" and ends at hired / rejected / withdrawn; a job
# picks which of these stages sit in between (its ``hiring_stages``).
PIPELINE_STAGES: tuple[str, ...] = ("screening", "interview", "offer")


def normalize_hiring_stages(stages: list[str]) -> list[str]:
    """Validate a job's hiring stages and return them in pipeline order.

    Raises ValueError for an unknown or repeated stage (used by pydantic
    validators, which turn it into a 422).
    """
    cleaned = [s.strip().lower() for s in stages]
    unknown = [s for s in cleaned if s not in PIPELINE_STAGES]
    if unknown:
        raise ValueError(
            f"Unknown hiring stage(s) {unknown}; choose from {list(PIPELINE_STAGES)}."
        )
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("Hiring stages must not repeat.")
    return [s for s in PIPELINE_STAGES if s in cleaned]
