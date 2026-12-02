"""Assistant orchestration: run a capability graph sync, streamed (SSE) or as a task.

Every finished run (success or failure) is recorded as an
``AssistantInteraction`` and an ``assistant.query`` event is staged in the
outbox **in the same commit** (for tasks, the task's final state joins that
commit too). Prometheus counters and an ``assistant.run`` span cover each run.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from pydantic import ValidationError as PydanticValidationError
from smarthire_common.enums import Role
from smarthire_common.events import (
    ASSISTANT_QUERY,
    TOPIC_ASSISTANT,
    EventEnvelope,
    stage_and_commit,
)
from smarthire_common.exceptions import (
    ForbiddenError,
    NotFoundError,
    SmartHireError,
    ValidationError,
)
from smarthire_common.logging import get_logger
from smarthire_common.security import CurrentIdentity
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.graphs import CAPABILITIES, Capability
from app.graphs.base import GraphDeps
from app.graphs.candidate import load_visible_job
from app.graphs.recruiter import load_candidate, load_job
from app.llm import LLMProvider
from app.metrics import ASSISTANT_LATENCY, ASSISTANT_REQUESTS, ASSISTANT_TASKS
from app.models import AssistantInteraction, AssistantTask
from app.retrieval import CandidateRetriever
from app.schemas import AssistantResponse, TaskRead, Usage

logger = get_logger(__name__)
tracer = trace.get_tracer("smarthire.ai_assistant.service")

TaskNotifier = Callable[[], None]


def get_capability(kind: str) -> Capability:
    cap = CAPABILITIES.get(kind)
    if cap is None:
        raise ValidationError(f"Unknown assistant capability '{kind}'.")
    return cap


def _strip_large(value: Any) -> Any:
    """Drop resume text from response data (it can be 20k chars and is not needed)."""
    if isinstance(value, dict):
        return {k: _strip_large(v) for k, v in value.items() if k != "resume_text"}
    if isinstance(value, list):
        return [_strip_large(v) for v in value]
    return value


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


class AssistantService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider: LLMProvider,
        retriever: CandidateRetriever,
        notify_task: TaskNotifier | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.provider = provider
        self.retriever = retriever
        self.notify_task = notify_task

    # --- validation + authorization ------------------------------------------

    def validate(self, cap: Capability, inputs: dict, identity: CurrentIdentity) -> dict:
        if identity.role != cap.role:
            raise ForbiddenError(f"Requires role: {cap.role.value}.")
        try:
            return cap.input_model.model_validate(inputs).model_dump(mode="json")
        except PydanticValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise ValidationError(f"Invalid input for {cap.kind}: {reason}") from exc

    async def precheck(self, cap: Capability, inputs: dict, identity: CurrentIdentity) -> None:
        """Fail fast (404/403) before any streaming or queuing starts.

        Recruiters may only use the assistant on jobs they own (when the job
        carries a recruiter_id); candidates only on publicly visible jobs, and
        always about themselves.
        """
        async with self.session_factory() as session:
            deps = self._deps(session, identity)
            if identity.role == Role.RECRUITER:
                if "job_id" in inputs:
                    job = await load_job(deps, inputs["job_id"])
                    if job.recruiter_id is not None and job.recruiter_id != identity.user_id:
                        raise ForbiddenError("You can only use the assistant on your own jobs.")
                if "candidate_id" in inputs:
                    await load_candidate(deps, inputs["candidate_id"])
            elif "job_id" in inputs:
                await load_visible_job(deps, inputs["job_id"])

    def _deps(self, session: AsyncSession, identity: CurrentIdentity) -> GraphDeps:
        return GraphDeps(
            session=session,
            provider=self.provider,
            retriever=self.retriever,
            user_id=identity.user_id,
            role=identity.role,
        )

    # --- execution --------------------------------------------------------------

    async def _execute(
        self,
        cap: Capability,
        inputs: dict,
        identity: CurrentIdentity,
        on_delta: Callable[[str], Any] | None = None,
    ) -> dict:
        state_in = {"kind": cap.kind, "inputs": inputs}
        async with self.session_factory() as session:
            deps = self._deps(session, identity)
            if on_delta is None:
                return await cap.graph.ainvoke(state_in, context=deps)
            final: dict = {}
            async for mode, chunk in cap.graph.astream(
                state_in, context=deps, stream_mode=["custom", "values"]
            ):
                if mode == "custom" and chunk.get("type") == "delta":
                    await on_delta(chunk["text"])
                elif mode == "values":
                    final = chunk
            return final

    async def _record(
        self,
        session: AsyncSession,
        *,
        cap: Capability,
        inputs: dict,
        identity: CurrentIdentity,
        mode: str,
        status: str,
        latency_ms: int,
        state: dict | None,
        task: AssistantTask | None = None,
        before_commit: Callable[[AssistantInteraction], None] | None = None,
    ) -> AssistantInteraction:
        state = state or {}
        interaction = AssistantInteraction(
            id=uuid.uuid4(),
            kind=cap.kind,
            role=identity.role.value,
            user_id=identity.user_id,
            job_id=uuid.UUID(inputs["job_id"]) if inputs.get("job_id") else None,
            candidate_id=(
                uuid.UUID(inputs["candidate_id"]) if inputs.get("candidate_id")
                else (identity.user_id if identity.role == Role.CANDIDATE else None)
            ),
            task_id=task.id if task else None,
            mode=mode,
            status=status,
            model=state.get("model"),
            input_tokens=int(state.get("input_tokens") or 0),
            output_tokens=int(state.get("output_tokens") or 0),
            latency_ms=latency_ms,
        )
        session.add(interaction)
        if before_commit is not None:
            before_commit(interaction)
        await stage_and_commit(
            session,
            TOPIC_ASSISTANT,
            EventEnvelope(
                type=ASSISTANT_QUERY,
                data={
                    "id": str(interaction.id),
                    "kind": interaction.kind,
                    "role": interaction.role,
                    "user_id": str(interaction.user_id),
                    "job_id": str(interaction.job_id) if interaction.job_id else None,
                    "candidate_id": (
                        str(interaction.candidate_id) if interaction.candidate_id else None
                    ),
                    "input_tokens": interaction.input_tokens,
                    "output_tokens": interaction.output_tokens,
                    "latency_ms": interaction.latency_ms,
                    "status": status,
                },
            ),
        )
        ASSISTANT_REQUESTS.labels(cap.kind, identity.role.value, status).inc()
        ASSISTANT_LATENCY.labels(cap.kind).observe(latency_ms / 1000)
        return interaction

    def _response(
        self, cap: Capability, state: dict, interaction: AssistantInteraction
    ) -> AssistantResponse:
        return AssistantResponse(
            interaction_id=interaction.id,
            kind=cap.kind,
            answer=state.get("answer", ""),
            data=_strip_large(state.get("data") or {}),
            model=state.get("model"),
            stop_reason=state.get("stop_reason"),
            usage=Usage(
                input_tokens=interaction.input_tokens, output_tokens=interaction.output_tokens
            ),
            latency_ms=interaction.latency_ms,
        )

    async def run(
        self, kind: str, inputs: dict, identity: CurrentIdentity
    ) -> AssistantResponse:
        """Run synchronously and return the full answer."""
        cap = get_capability(kind)
        inputs = self.validate(cap, inputs, identity)
        await self.precheck(cap, inputs, identity)
        with tracer.start_as_current_span("assistant.run") as span:
            span.set_attribute("smarthire.assistant.kind", kind)
            span.set_attribute("smarthire.assistant.role", identity.role.value)
            span.set_attribute("smarthire.assistant.mode", "sync")
            started = time.perf_counter()
            try:
                state = await self._execute(cap, inputs, identity)
            except Exception as exc:
                span.record_exception(exc)
                await self._record_failure(cap, inputs, identity, "sync", started)
                raise
            async with self.session_factory() as session:
                interaction = await self._record(
                    session, cap=cap, inputs=inputs, identity=identity, mode="sync",
                    status="succeeded", latency_ms=_ms(started), state=state,
                )
            return self._response(cap, state, interaction)

    async def _record_failure(self, cap, inputs, identity, mode, started) -> None:
        try:
            async with self.session_factory() as session:
                await self._record(
                    session, cap=cap, inputs=inputs, identity=identity, mode=mode,
                    status="failed", latency_ms=_ms(started), state=None,
                )
        except Exception:
            logger.exception("Could not record failed assistant run (%s)", cap.kind)

    async def prepare_stream(
        self, kind: str, inputs: dict, identity: CurrentIdentity
    ) -> tuple[Capability, dict]:
        cap = get_capability(kind)
        inputs = self.validate(cap, inputs, identity)
        await self.precheck(cap, inputs, identity)
        return cap, inputs

    async def stream(
        self, cap: Capability, inputs: dict, identity: CurrentIdentity
    ) -> AsyncIterator[str]:
        """Server-Sent Events: ``delta`` events with text, then ``final`` (or ``error``)."""
        queue: asyncio.Queue = asyncio.Queue()
        started = time.perf_counter()

        async def on_delta(text: str) -> None:
            await queue.put(("delta", text))

        async def worker() -> None:
            with tracer.start_as_current_span("assistant.run") as span:
                span.set_attribute("smarthire.assistant.kind", cap.kind)
                span.set_attribute("smarthire.assistant.role", identity.role.value)
                span.set_attribute("smarthire.assistant.mode", "stream")
                try:
                    state = await self._execute(cap, inputs, identity, on_delta)
                    async with self.session_factory() as session:
                        interaction = await self._record(
                            session, cap=cap, inputs=inputs, identity=identity, mode="stream",
                            status="succeeded", latency_ms=_ms(started), state=state,
                        )
                    await queue.put(("final", self._response(cap, state, interaction)))
                except Exception as exc:
                    span.record_exception(exc)
                    await self._record_failure(cap, inputs, identity, "stream", started)
                    await queue.put(("error", exc))

        task = asyncio.create_task(worker())
        finished = False
        try:
            yield _sse("start", {"kind": cap.kind})
            while True:
                event, payload = await queue.get()
                if event == "delta":
                    yield _sse("delta", {"text": payload})
                elif event == "final":
                    finished = True
                    yield _sse("final", payload.model_dump(mode="json"))
                    break
                else:
                    status = payload.status_code if isinstance(payload, SmartHireError) else 500
                    detail = (
                        payload.detail if isinstance(payload, SmartHireError)
                        else "The AI assistant failed to answer."
                    )
                    if not isinstance(payload, SmartHireError):
                        logger.error("Streamed assistant run failed: %s", payload)
                    finished = True
                    yield _sse("error", {"status_code": status, "detail": detail})
                    break
        finally:
            if finished:
                await task
            elif not task.done():  # client went away: stop generating
                task.cancel()

    # --- async tasks --------------------------------------------------------------

    async def submit(self, kind: str, inputs: dict, identity: CurrentIdentity) -> TaskRead:
        cap = get_capability(kind)
        inputs = self.validate(cap, inputs, identity)
        await self.precheck(cap, inputs, identity)
        async with self.session_factory() as session:
            task = AssistantTask(
                id=uuid.uuid4(),
                kind=cap.kind,
                status="pending",
                input=inputs,
                owner_id=identity.user_id,
                owner_role=identity.role.value,
                attempts=0,
            )
            session.add(task)
            await session.commit()
            await session.refresh(task)
        ASSISTANT_TASKS.labels(cap.kind, "submitted").inc()
        if self.notify_task is not None:
            self.notify_task()
        return TaskRead.model_validate(task)

    async def get_task(self, task_id: uuid.UUID, identity: CurrentIdentity) -> TaskRead:
        async with self.session_factory() as session:
            task = await session.get(AssistantTask, task_id)
        # Owner only; a foreign task is reported as missing (no existence leak).
        if task is None or task.owner_id != identity.user_id:
            raise NotFoundError(f"Task {task_id} not found.")
        return TaskRead.model_validate(task)

    async def list_tasks(
        self, identity: CurrentIdentity, *, limit: int, offset: int
    ) -> tuple[list[TaskRead], int]:
        async with self.session_factory() as session:
            base = select(AssistantTask).where(AssistantTask.owner_id == identity.user_id)
            total = await session.scalar(select(func.count()).select_from(base.subquery()))
            rows = await session.scalars(
                base.order_by(AssistantTask.created_at.desc()).limit(limit).offset(offset)
            )
            return [TaskRead.model_validate(t) for t in rows.all()], int(total or 0)

    async def execute_task(self, task_id: uuid.UUID) -> None:
        """Run a claimed task (status ``running``) to completion. Used by the worker."""
        async with self.session_factory() as session:
            task = await session.get(AssistantTask, task_id)
            if task is None or task.status != "running":
                return
            cap = get_capability(task.kind)
            identity = CurrentIdentity(user_id=task.owner_id, role=Role(task.owner_role))
            inputs = dict(task.input)

        with tracer.start_as_current_span("assistant.run") as span:
            span.set_attribute("smarthire.assistant.kind", cap.kind)
            span.set_attribute("smarthire.assistant.role", identity.role.value)
            span.set_attribute("smarthire.assistant.mode", "async")
            span.set_attribute("smarthire.assistant.task_id", str(task_id))
            started = time.perf_counter()
            state: dict | None = None
            error: str | None = None
            try:
                state = await self._execute(cap, inputs, identity)
            except SmartHireError as exc:
                span.record_exception(exc)
                error = exc.detail
            except Exception as exc:  # never let one task kill the worker
                span.record_exception(exc)
                logger.exception("Assistant task %s failed", task_id)
                error = "The AI assistant failed to complete this task."

            status = "failed" if error else "succeeded"
            async with self.session_factory() as session:
                task = await session.get(AssistantTask, task_id)
                if task is None:
                    return

                def finish(interaction: AssistantInteraction, task=task) -> None:
                    # Task outcome, interaction and outbox event share one commit.
                    task.status = status
                    task.error = error
                    task.finished_at = datetime.now(UTC)
                    if state is not None and not error:
                        task.result = self._response(cap, state, interaction).model_dump(
                            mode="json"
                        )

                await self._record(
                    session, cap=cap, inputs=inputs, identity=identity, mode="async",
                    status=status, latency_ms=_ms(started), state=state, task=task,
                    before_commit=finish,
                )
            ASSISTANT_TASKS.labels(cap.kind, status).inc()


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)
