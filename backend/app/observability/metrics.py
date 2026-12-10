"""Prometheus metrics registry and standard instruments.

Only the platform-level HTTP instruments live here for now; module-specific metrics
(model calls, tool invocations, eval scores) are registered where they are produced.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

REGISTRY = CollectorRegistry()

HTTP_REQUESTS = Counter(
    "agentforge_http_requests_total",
    "Total HTTP requests.",
    labelnames=("method", "path", "status"),
    registry=REGISTRY,
)

HTTP_LATENCY = Histogram(
    "agentforge_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    labelnames=("method", "path"),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)

BUILD_INFO = Gauge(
    "agentforge_build_info",
    "Build metadata; always 1.",
    labelnames=("version", "env"),
    registry=REGISTRY,
)

READY = Gauge(
    "agentforge_ready",
    "1 when the service is ready, 0 otherwise.",
    registry=REGISTRY,
)


# --- LLM / tool instruments (recorded where the calls happen) ---------------------

LLM_CALLS = Counter(
    "agentforge_llm_calls_total",
    "Total model invocations.",
    labelnames=("alias", "model", "status", "cache_hit"),
    registry=REGISTRY,
)

LLM_LATENCY = Histogram(
    "agentforge_llm_latency_ms",
    "Model invocation latency in milliseconds.",
    labelnames=("alias", "model"),
    buckets=(50, 100, 250, 500, 1000, 2000, 5000, 10000, 30000),
    registry=REGISTRY,
)

LLM_TOKENS = Counter(
    "agentforge_llm_tokens_total",
    "Total tokens consumed.",
    labelnames=("alias", "model", "type"),
    registry=REGISTRY,
)

TOOL_CALLS = Counter(
    "agentforge_tool_calls_total",
    "Total tool invocations.",
    labelnames=("tool", "status"),
    registry=REGISTRY,
)

TOOL_LATENCY = Histogram(
    "agentforge_tool_latency_ms",
    "Tool invocation latency in milliseconds.",
    labelnames=("tool",),
    buckets=(10, 50, 100, 250, 500, 1000, 5000, 30000),
    registry=REGISTRY,
)

LLM_COST = Counter(
    "agentforge_llm_cost_usd_total",
    "Accumulated model cost in USD.",
    labelnames=("alias", "model"),
    registry=REGISTRY,
)

BUDGET_RATIO = Gauge(
    "agentforge_budget_usage_ratio",
    "Fraction of the tenant budget consumed (daily or monthly scope).",
    labelnames=("tenant", "scope"),
    registry=REGISTRY,
)

RAG_EMPTY_RECALL = Counter(
    "agentforge_rag_empty_recall_total",
    "Grounded-answer requests refused because retrieval produced no usable evidence.",
    registry=REGISTRY,
)


def observe_cost(*, alias: str, model: str, cost: float) -> None:
    try:
        if cost > 0:
            LLM_COST.labels(alias=alias, model=model).inc(cost)
    except Exception:  # pragma: no cover
        pass


def observe_budget(*, tenant: str, scope: str, ratio: float) -> None:
    try:
        BUDGET_RATIO.labels(tenant=tenant, scope=scope).set(max(0.0, ratio))
    except Exception:  # pragma: no cover
        pass


def observe_empty_recall() -> None:
    try:
        RAG_EMPTY_RECALL.inc()
    except Exception:  # pragma: no cover
        pass


def observe_llm(
    *,
    alias: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int,
    cache_hit: bool,
    status: str = "ok",
) -> None:
    """Best-effort Prometheus update for one model call."""
    try:
        LLM_CALLS.labels(
            alias=alias, model=model, status=status, cache_hit=str(cache_hit).lower()
        ).inc()
        LLM_LATENCY.labels(alias=alias, model=model).observe(latency_ms)
        LLM_TOKENS.labels(alias=alias, model=model, type="input").inc(prompt_tokens)
        LLM_TOKENS.labels(alias=alias, model=model, type="output").inc(completion_tokens)
    except Exception:  # pragma: no cover - metrics must never break a request
        pass


def observe_tool(*, tool: str, latency_ms: int, status: str) -> None:
    try:
        TOOL_CALLS.labels(tool=tool, status=status).inc()
        TOOL_LATENCY.labels(tool=tool).observe(latency_ms)
    except Exception:  # pragma: no cover
        pass


def render_metrics() -> bytes:
    """Serialize the registry in Prometheus text exposition format."""
    return generate_latest(REGISTRY)
