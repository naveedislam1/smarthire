"""Analytics read side: computes Part A metrics from the fact tables.

SQL is kept dialect-portable so the exact same queries run on SQLite (tests) and
Postgres (prod). ``func.date`` works on both; time-to-hire is computed in Python
(fetch the timestamp pairs, subtract) to avoid Postgres-only interval functions.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ApplicationFact,
    AssistantFact,
    CandidateFact,
    JobFact,
    SystemErrorFact,
    UserFact,
)

_PUBLISHED_STATUSES = ("published", "ready")


class AnalyticsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def metrics(self) -> dict:
        session = self.session

        total_candidates = (
            await session.scalar(select(func.count()).select_from(CandidateFact))
        ) or 0

        total_recruiters = (
            await session.scalar(
                select(func.count())
                .select_from(UserFact)
                .where(UserFact.role == "recruiter")
            )
        ) or 0

        total_jobs_published = (
            await session.scalar(
                select(func.count())
                .select_from(JobFact)
                .where(JobFact.status.in_(_PUBLISHED_STATUSES))
            )
        ) or 0

        failed_workflows = (
            await session.scalar(
                select(func.count())
                .select_from(JobFact)
                .where(JobFact.status == "failed")
            )
        ) or 0

        # Background tasks that failed for good (dead-lettered events), by consumer.
        error_rows = (
            await session.execute(
                select(SystemErrorFact.consumer_group, func.count())
                .group_by(SystemErrorFact.consumer_group)
                .order_by(SystemErrorFact.consumer_group)
            )
        ).all()
        system_errors_by_consumer = dict(error_rows)

        total_applications = (
            await session.scalar(select(func.count()).select_from(ApplicationFact))
        ) or 0

        reached_interview = (
            await session.scalar(
                select(func.count())
                .select_from(ApplicationFact)
                .where(ApplicationFact.reached_interview.is_(True))
            )
        ) or 0

        distinct_candidates = (
            await session.scalar(
                select(func.count(func.distinct(ApplicationFact.candidate_id)))
            )
        ) or 0

        # New applications grouped by calendar day (date() is portable).
        date_col = func.date(ApplicationFact.created_at)
        rows = (
            await session.execute(
                select(date_col.label("date"), func.count().label("count"))
                .group_by(date_col)
                .order_by(date_col)
            )
        ).all()
        new_applications_over_time = [
            {"date": str(date), "count": count} for date, count in rows
        ]

        # Top 5 most-applied jobs (descending by application count).
        job_rows = (
            await session.execute(
                select(
                    ApplicationFact.job_id, func.count().label("count")
                )
                .group_by(ApplicationFact.job_id)
                .order_by(func.count().desc())
                .limit(5)
            )
        ).all()
        most_applied_jobs = [
            {"job_id": str(job_id), "count": count} for job_id, count in job_rows
        ]

        # Time-to-hire in Python for dialect portability.
        hire_rows = (
            await session.execute(
                select(
                    ApplicationFact.created_at, ApplicationFact.hired_at
                ).where(ApplicationFact.hired_at.is_not(None))
            )
        ).all()
        if hire_rows:
            total_seconds = sum(
                (hired_at - created_at).total_seconds()
                for created_at, hired_at in hire_rows
            )
            average_time_to_hire_seconds: float | None = total_seconds / len(hire_rows)
        else:
            average_time_to_hire_seconds = None

        application_to_interview_rate = reached_interview / max(1, total_applications)
        average_applications_per_candidate = total_applications / max(
            1, distinct_candidates
        )

        return {
            "total_candidates": total_candidates,
            "total_recruiters": total_recruiters,
            "total_jobs_published": total_jobs_published,
            "new_applications_over_time": new_applications_over_time,
            "application_to_interview_rate": float(application_to_interview_rate),
            "average_time_to_hire_seconds": average_time_to_hire_seconds,
            "most_applied_jobs": most_applied_jobs,
            "average_applications_per_candidate": float(
                average_applications_per_candidate
            ),
            "failed_workflows": failed_workflows,
            "system_errors": sum(system_errors_by_consumer.values()),
            "system_errors_by_consumer": system_errors_by_consumer,
            "ai_assistant_usage": await self.assistant_usage(),
        }

    async def assistant_usage(self) -> dict:
        """Part B metric: AI assistant usage (queries by role, summaries, per kind)."""
        session = self.session
        by_role = dict(
            (
                await session.execute(
                    select(AssistantFact.role, func.count()).group_by(AssistantFact.role)
                )
            ).all()
        )
        by_kind = dict(
            (
                await session.execute(
                    select(AssistantFact.kind, func.count())
                    .group_by(AssistantFact.kind)
                    .order_by(AssistantFact.kind)
                )
            ).all()
        )
        summaries = (
            await session.scalar(
                select(func.count())
                .select_from(AssistantFact)
                .where(
                    AssistantFact.kind == "resume_summary",
                    AssistantFact.status == "succeeded",
                )
            )
        ) or 0
        return {
            "recruiter_queries": by_role.get("recruiter", 0),
            "candidate_queries": by_role.get("candidate", 0),
            "summaries_generated": summaries,
            "by_kind": by_kind,
        }
