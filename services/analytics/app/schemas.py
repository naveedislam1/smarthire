"""Analytics API schemas (plain read models — computed, not ORM-backed)."""

from datetime import datetime

from pydantic import BaseModel


class DatePoint(BaseModel):
    date: str
    count: int


class JobCount(BaseModel):
    job_id: str
    count: int


class MetricsRead(BaseModel):
    total_candidates: int
    total_recruiters: int
    total_jobs_published: int
    new_applications_over_time: list[DatePoint]
    application_to_interview_rate: float
    average_time_to_hire_seconds: float | None
    most_applied_jobs: list[JobCount]
    average_applications_per_candidate: float
    # Job-publishing workflows that ended failed.
    failed_workflows: int
    # Background tasks (event handlers) that failed after retries and were
    # dead-lettered, in total and per consumer group.
    system_errors: int = 0
    system_errors_by_consumer: dict[str, int] = {}


class TimelineEvent(BaseModel):
    event_id: str
    type: str
    occurred_at: datetime
    data: dict
    entity_ids: list[str]
