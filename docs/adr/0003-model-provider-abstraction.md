# ADR 0003 — Model provider abstraction and gateway-owned routing

- **Status**: Accepted
- **Context**: The platform must talk to many model backends (local Ollama, OpenAI /
  Azure OpenAI / vLLM / third-party compatible endpoints, AWS Bedrock) without letting
  business code couple to any SDK. We also need alias resolution, budget enforcement,
  caching, metering and fallback in one place, and a zero-cost default for local runs.

## Decision

- Business code depends only on `app.gateway.ModelGateway`; it names a **model alias**
  (`cheap` / `balanced` / `powerful`), never a provider or SDK. A test enforces the
  absence of direct `openai` / `litellm` / `anthropic` / `ollama` imports outside
  `app/gateway`.
- Providers are thin HTTP clients behind a single `ModelProvider` contract with
  `complete()`, `stream()` and `embed()`. The default is **Ollama** (local, zero cost).
- The gateway owns cross-cutting concerns: alias → concrete model resolution from
  `model_registry`/`model_aliases`, route strategy (`cost_first` / `latency_first` /
  `capability` / `fallback`), exact-match cache, retry with exponential backoff,
  provider fallback, tenant budget enforcement and the `llm_calls` cost ledger.
- **Bedrock is optional**: it is used only when credentials *and* the optional
  `botocore` dependency are present; otherwise the provider reports itself unavailable
  and the gateway silently falls back. This satisfies "no credentials ⇒ skip, don't
  error" without adding botocore to the default install.

## Rationale

- One integration point for changing provider choice, keys, timeouts and retries.
- Alias indirection lets evaluation/rollout change models without code changes.
- Local-first default keeps the whole stack runnable at zero cost.

## Consequences

- Adding a provider means implementing `ModelProvider` and registering it in the
  provider factory — no changes to callers.
- Bedrock streaming runs as a single terminal chunk until an event-stream framer is
  added; incremental Bedrock streaming is a follow-up, not a silent gap.
- Semantic (embedding-similarity) cache is Phase 2; only exact-match caching ships now.
