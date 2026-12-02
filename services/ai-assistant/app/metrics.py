"""Prometheus metrics for assistant interactions (served on the shared /metrics)."""

from prometheus_client import Counter, Histogram

ASSISTANT_REQUESTS = Counter(
    "smarthire_assistant_requests_total",
    "Assistant runs finished, by capability, caller role and outcome.",
    ["kind", "role", "status"],
)
LLM_TOKENS = Counter(
    "smarthire_llm_tokens_total",
    "LLM tokens consumed by the assistant (direction = input | output).",
    ["direction"],
)
ASSISTANT_LATENCY = Histogram(
    "smarthire_assistant_latency_seconds",
    "End-to-end latency of one assistant run (retrieval + generation).",
    ["kind"],
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160, 320),
)
ASSISTANT_TASKS = Counter(
    "smarthire_assistant_tasks_total",
    "Async assistant tasks by lifecycle transition (submitted | succeeded | failed | requeued).",
    ["kind", "transition"],
)
