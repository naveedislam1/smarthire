"""LLM providers behind one small interface.

* :class:`AnthropicProvider` calls Claude through the official Anthropic Python
  SDK. Credentials are resolved by the SDK at runtime (``ANTHROPIC_API_KEY``,
  ``ANTHROPIC_AUTH_TOKEN`` or an ``ant auth login`` profile) — nothing is
  hardcoded here. It always streams (long outputs never hit HTTP timeouts),
  uses adaptive thinking with an explicit ``output_config.effort``, opts into
  server-side refusal fallbacks, and checks ``stop_reason == "refusal"``.
* :class:`OfflineProvider` is deterministic and makes no network calls. It
  returns the rule-based answer each graph computes from the retrieved data, so
  tests (and a deployment without an API key) still get useful output.

Every call runs inside an OpenTelemetry span carrying ``gen_ai.*`` attributes,
and token usage is counted in Prometheus.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from opentelemetry import trace
from smarthire_common.logging import get_logger

from app.config import settings
from app.errors import LLMError, LLMRefusalError, LLMUnavailableError
from app.metrics import LLM_TOKENS

logger = get_logger(__name__)
tracer = trace.get_tracer("smarthire.ai_assistant.llm")

DeltaCallback = Callable[[str], Awaitable[None]]

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class LLMRequest:
    kind: str
    system: str
    prompt: str
    effort: str = "medium"  # low | medium | high | xhigh | max
    max_tokens: int | None = None
    # Deterministic answer computed from the retrieved data; the offline
    # provider returns it verbatim.
    offline_answer: str = ""


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None


class LLMProvider(Protocol):
    name: str

    async def generate(
        self, request: LLMRequest, on_delta: DeltaCallback | None = None
    ) -> LLMResult: ...


def _record_usage(span, result: LLMResult) -> None:
    span.set_attribute("gen_ai.response.model", result.model)
    span.set_attribute("gen_ai.usage.input_tokens", result.input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", result.output_tokens)
    if result.stop_reason:
        span.set_attribute("gen_ai.response.finish_reasons", [result.stop_reason])
    LLM_TOKENS.labels("input").inc(result.input_tokens)
    LLM_TOKENS.labels("output").inc(result.output_tokens)


class OfflineProvider:
    """Deterministic provider: no network, no key. Streams the answer word by word."""

    name = "offline"
    model = "offline-rules-v1"

    async def generate(
        self, request: LLMRequest, on_delta: DeltaCallback | None = None
    ) -> LLMResult:
        with tracer.start_as_current_span("llm.generate") as span:
            span.set_attribute("gen_ai.system", self.name)
            span.set_attribute("gen_ai.request.model", self.model)
            span.set_attribute("smarthire.assistant.kind", request.kind)
            text = request.offline_answer or "No answer could be generated offline."
            if on_delta is not None:
                words = text.split(" ")
                for i, word in enumerate(words):
                    await on_delta(word if i == 0 else " " + word)
                    await asyncio.sleep(0)
            # Rough token estimates so usage analytics are non-zero offline.
            result = LLMResult(
                text=text,
                model=self.model,
                input_tokens=max(1, len((request.system + request.prompt).split())),
                output_tokens=max(1, len(text.split())),
                stop_reason="end_turn",
            )
            _record_usage(span, result)
            return result


class AnthropicProvider:
    """Claude via the Anthropic SDK (streaming, adaptive thinking, fallbacks)."""

    name = "anthropic"

    def __init__(self, model: str | None = None, client=None) -> None:
        self.model = model or settings.llm_model
        self._client = client

    def _get_client(self):
        if self._client is None:
            import anthropic

            try:
                # Zero-arg constructor: the SDK resolves credentials itself.
                self._client = anthropic.AsyncAnthropic(timeout=settings.llm_timeout_seconds)
            except anthropic.AnthropicError as exc:
                raise LLMUnavailableError(
                    "The AI assistant is not configured (no Anthropic credentials)."
                ) from exc
        return self._client

    async def generate(
        self, request: LLMRequest, on_delta: DeltaCallback | None = None
    ) -> LLMResult:
        import anthropic

        client = self._get_client()
        kwargs: dict = {
            "model": self.model,
            "max_tokens": request.max_tokens or settings.llm_max_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": request.prompt}],
            # Claude Opus 5.5: thinking is always adaptive; depth is set by effort.
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": request.effort},
        }
        if settings.llm_server_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"

        with tracer.start_as_current_span("llm.generate") as span:
            span.set_attribute("gen_ai.system", "anthropic")
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.request.model", self.model)
            span.set_attribute("gen_ai.request.max_tokens", kwargs["max_tokens"])
            span.set_attribute("smarthire.llm.effort", request.effort)
            span.set_attribute("smarthire.assistant.kind", request.kind)
            try:
                async with client.beta.messages.stream(**kwargs) as stream:
                    async for event in stream:
                        if event.type == "text" and on_delta is not None:
                            await on_delta(event.text)
                    final = await stream.get_final_message()
            except anthropic.AuthenticationError as exc:
                span.record_exception(exc)
                raise LLMUnavailableError("The AI assistant's credentials were rejected.") from exc
            except anthropic.PermissionDeniedError as exc:
                span.record_exception(exc)
                raise LLMUnavailableError("The AI assistant lacks API permissions.") from exc
            except anthropic.BadRequestError as exc:
                span.record_exception(exc)
                logger.error("LLM rejected request (%s): %s", request.kind, exc.message)
                raise LLMError() from exc
            except anthropic.RateLimitError as exc:
                span.record_exception(exc)
                raise LLMUnavailableError("The AI assistant is rate-limited; retry later.") from exc
            except anthropic.APIStatusError as exc:
                span.record_exception(exc)
                if exc.status_code >= 500:
                    raise LLMUnavailableError() from exc
                raise LLMError() from exc
            except anthropic.APIConnectionError as exc:  # includes timeouts
                span.record_exception(exc)
                raise LLMUnavailableError() from exc

            # Served by a fallback model? Only text after the last switch counts.
            blocks = list(final.content)
            last_switch = max(
                (i for i, b in enumerate(blocks) if b.type == "fallback"), default=-1
            )
            if last_switch >= 0:
                logger.info("LLM request %s served by fallback model %s", request.kind, final.model)
                span.set_attribute("smarthire.llm.fallback", True)
            text = "".join(b.text for b in blocks[last_switch + 1 :] if b.type == "text")
            usage = final.usage
            result = LLMResult(
                text=text,
                model=final.model,
                input_tokens=(usage.input_tokens or 0)
                + (usage.cache_read_input_tokens or 0)
                + (usage.cache_creation_input_tokens or 0),
                output_tokens=usage.output_tokens or 0,
                stop_reason=final.stop_reason,
            )
            _record_usage(span, result)

            if final.stop_reason == "refusal":
                details = getattr(final, "stop_details", None)
                category = getattr(details, "category", None) if details else None
                span.set_attribute("smarthire.llm.refusal_category", str(category))
                raise LLMRefusalError(
                    "The AI assistant declined this request"
                    + (f" (category: {category})." if category else ".")
                )
            if final.stop_reason == "max_tokens":
                logger.warning("LLM output for %s hit max_tokens; answer truncated", request.kind)
            return result


_provider: LLMProvider | None = None


def get_provider() -> LLMProvider:
    """Module-level provider singleton selected by ``LLM_PROVIDER``."""
    global _provider
    if _provider is None:
        _provider = (
            OfflineProvider() if settings.llm_provider == "offline" else AnthropicProvider()
        )
    return _provider
