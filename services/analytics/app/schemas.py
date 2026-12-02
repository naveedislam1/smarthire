"""Analytics API schemas (plain read models — computed, not ORM-backed)."""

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
    failed_workflows: int
