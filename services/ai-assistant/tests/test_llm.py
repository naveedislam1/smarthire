"""LLM providers. The Anthropic provider is exercised against a fake SDK client —
tests never call the real API."""

from types import SimpleNamespace

import anthropic
import httpx
import pytest
from app.errors import LLMRefusalError, LLMUnavailableError
from app.llm import AnthropicProvider, LLMRequest, OfflineProvider


class _FakeStream:
    def __init__(self, events, final):
        self._events = events
        self._final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def gen():
            for e in self._events:
                yield e
        return gen()

    async def get_final_message(self):
        return self._final


class _FakeClient:
    def __init__(self, events=(), final=None, error: Exception | None = None):
        self.calls: list[dict] = []
        outer = self

        class _Messages:
            def stream(self, **kwargs):
                outer.calls.append(kwargs)
                if error is not None:
                    raise error
                return _FakeStream(list(events), final)

        self.beta = SimpleNamespace(messages=_Messages())


def _final(blocks, stop_reason="end_turn", model="claude-opus-5-5", stop_details=None):
    return SimpleNamespace(
        content=blocks,
        model=model,
        stop_reason=stop_reason,
        stop_details=stop_details,
        usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                              cache_read_input_tokens=0, cache_creation_input_tokens=None),
    )


def _text(t):
    return SimpleNamespace(type="text", text=t)


REQ = LLMRequest(kind="candidate_fit", system="sys", prompt="hello", effort="low")


async def test_anthropic_provider_request_shape_and_streaming() -> None:
    events = [SimpleNamespace(type="text", text="Hel"), SimpleNamespace(type="text", text="lo")]
    client = _FakeClient(events, _final([SimpleNamespace(type="thinking", thinking=""),
                                         _text("Hello")]))
    deltas: list[str] = []

    async def on_delta(t):
        deltas.append(t)

    result = await AnthropicProvider(client=client).generate(REQ, on_delta)
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"] == {"effort": "low"}
    assert call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["fallbacks"] == "default"
    assert call["system"] == "sys"
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    assert deltas == ["Hel", "lo"]
    assert result.text == "Hello"
    assert (result.input_tokens, result.output_tokens) == (100, 20)


async def test_anthropic_provider_keeps_only_text_after_fallback_switch() -> None:
    blocks = [_text("partial"), SimpleNamespace(type="fallback"), _text("rescued")]
    client = _FakeClient([], _final(blocks, model="claude-opus-4-8"))
    result = await AnthropicProvider(client=client).generate(REQ)
    assert result.text == "rescued" and result.model == "claude-opus-4-8"


async def test_anthropic_provider_refusal() -> None:
    client = _FakeClient([], _final([], stop_reason="refusal",
                                    stop_details=SimpleNamespace(category="cyber")))
    with pytest.raises(LLMRefusalError) as exc:
        await AnthropicProvider(client=client).generate(REQ)
    assert "cyber" in exc.value.detail


async def test_anthropic_provider_maps_sdk_errors() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(429, request=request)
    err = anthropic.RateLimitError("slow down", response=response, body=None)
    with pytest.raises(LLMUnavailableError):
        await AnthropicProvider(client=_FakeClient(error=err)).generate(REQ)
    conn = anthropic.APIConnectionError(request=request)
    with pytest.raises(LLMUnavailableError):
        await AnthropicProvider(client=_FakeClient(error=conn)).generate(REQ)


async def test_offline_provider_is_deterministic() -> None:
    req = LLMRequest(kind="x", system="s", prompt="p", offline_answer="one two three")
    chunks: list[str] = []

    async def on_delta(t):
        chunks.append(t)

    a = await OfflineProvider().generate(req, on_delta)
    b = await OfflineProvider().generate(req)
    assert a.text == b.text == "one two three" == "".join(chunks)
