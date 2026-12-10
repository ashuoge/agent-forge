# Architecture

## Goals

AgentForge separates two artifacts that most platforms conflate:

- **Code artifact** — the service image, identified by an immutable digest.
- **Behaviour artifact** — `agent.yaml` + prompts + policies + eval references, identified
  by a deterministic `artifact_hash`.

Either can be built, verified, canaried and rolled back on its own. A behaviour rollback
swaps a hash reference and takes effect in ≤30s **without restarting the process**.

## Runtime layers

| Layer | Responsibility |
|---|---|
| Console | React + TS + Vite; custom fetch-based SSE parser; generative UI |
| API | FastAPI; request-id → auth → tenant context → rate-limit → input guardrails → audit → timing |
| M1 Model gateway | provider abstraction, model aliases, routing, metering, cache, quota, fallback |
| M2 Agent runtime | AgentSpec, LangGraph templates, Temporal workflows, memory, context budget |
| M3 MCP gateway | tool contracts, validation, ACL, OPA param policy, scheduling, MCP server/client |
| M4 RAG | async ingestion, chunking, hybrid retrieval, rerank, citations, injection defence |
| M5 Multi-agent | planner/executor/critic, A2A messaging, skills registry |
| M6 Evals | golden sets, RAG/generation/trajectory metrics, three-gate release checks, judge calibration |
| M7 Observability | OTel GenAI semconv traces, Prometheus metrics, structured logs, cost ledger, drift |
| M8 Governance | tenancy, RBAC, ACL, immutable audit, encrypted secrets, guardrails, sandbox |
| M10 Behaviour artifacts | `agent.yaml` compiler, hash, versions, canary slots, rollback |
| M11 Delivery | dual pipelines, GitOps, Argo Rollouts, signing/SBOM, migrations |
| M12 Agentic SRE | alert → context → hypotheses → tiered actions (L0–L3) → verification → postmortem |

## Storage

- **PostgreSQL 16** — metadata; every business table carries `tenant_id`, filtered at the
  ORM layer via `with_loader_criteria`. Audit logs are insert-only.
- **Redis 7** — cache, lightweight queues, session state.
- **Qdrant** — vectors (behind a `VectorStore` interface; PGVector swappable).
- **Object storage** — raw files, behavior artifact bundles, SBOMs, model adapters.

## Agent run

A run turns one user message into a stream of Server-Sent Events and a persisted
transcript:

```
system + history → react graph → reason → (tool_call → tool_result → reason)*
                 → token → done
```

- Every model call goes through the M1 gateway by **alias**; every tool call through the
  M3 gateway (catalogue → ACL → policy → validation → execute → audit). The graph never
  talks to a provider SDK or a tool body directly.
- The `AgentSpec` (graph template, alias, tool allow-list, guardrails, turn/timeout/cost
  budget) is resolved from the pinned `agent_version` — behaviour, not code.
- Safety valves: same tool + identical args `loop_threshold` times → `loop_detected`;
  `max_turns` reached → `max_turns_exceeded`; overall `timeout_s` → `timeout`.
- Default engine runs the graph in-process (`AgentExecutor`); with `temporal.enabled` the
  same turn runs as a Temporal workflow whose activities are the graph nodes, and the API
  relays the run's events from Redis. Either way the transcript is persisted, so a
  disconnected client can resume by `session_id`.

## Multi-agent (M5)

`spec.graph: plan_execute` swaps the react loop for a planner → executor → critic graph:

```
task → planner (data/policy/summary intents + tool allow-list) → ≥3 steps
     → executor (tools through the M3 gateway, artifacts + citations)
     → critic (structured diff) ──fail & rounds<2──> executor rework
                                └──pass/fail─> final (needs_review when unresolved)
```

- Every hand-off is written to `a2a_messages` (from/to/intent/payload/artifacts) and mirrored
  as an `a2a x->y` span, so a run is replayable from the trace timeline or
  `GET /a2a/traces/{trace_id}`.
- Agent Cards (`GET /a2a/agents`) are derived from the agent, its production version and its
  skills; no second registry to drift.
- Skills (`skills/<name>.yaml`) bundle tools + prompt fragment + examples + version. The
  registry caches by mtime, so a new version applies to the next request without a restart;
  the agent references skills in `spec.skills.allow`, which is part of the artifact hash.

## Behaviour artifacts

`agents/{name}/agent.yaml` is the behaviour source of truth; `prompts/**` and
`policies/**` are referenced by relative path with an optional `@sha256` digest.

```
agent.yaml → schema validate → resolve + verify refs → prompt lint → runtime spec
           → artifact_hash (canonical, content-addressed) → agent_versions row
```

- **Compile** (`BehaviorCompiler`): schema validation, `@sha256` verification, prompt linting
  (template variables, length, banned words, injection self-check), then a deterministic
  hash over the canonical manifest + resolved file contents.
- **Register** (`BehaviorRegistry`): idempotent on `(agent_id, artifact_hash)`; a version
  records `parent_hash` = the current production version. Statuses move
  `draft → staging → production → deprecated`; promoting one demotes the previous production.
- **Slots** (`SlotService`): per `(agent, env)` traffic percentages. The runtime resolves the
  version for a session from the slots (weighted) and pins it, so canary and rollback are
  pointer swaps — no restart.
- **Diff** (`diff_versions`): structured spec + prompt-digest comparison between two versions.
- Every run records `artifact_hash` on the user/assistant messages and returns it as the
  `X-Artifact-Hash` response header; `POST /agents` compiles and registers,
  `POST /agents/{id}/publish` and `/rollback` move traffic.
- CLI: `python scripts/compile_behavior.py [--write DIR] [--register --tenant <name>]`.

## Knowledge base (RAG)

```
upload → parse → clean → chunk → embed → upsert (Qdrant) + persist (PG)
query  → rewrite → vector(top-k) || full-text → fuse (RRF) → rerank → injection scan → answer
```

- **Ingestion** (`IngestionService`) is asynchronous and resumable: the document moves
  `pending → processing → ready` (or `failed` with a reason). Chunks are keyed by `seq`, so a
  rerun re-embeds only new or changed rows and deletes stale ones — never a full re-index.
- **Parsing** covers txt, Markdown, HTML, CSV, XLSX, PDF and DOCX; a PDF with no extractable
  text fails with an explicit reason instead of silently producing an empty document (OCR is
  out of scope). Unsupported but textual formats fall back to plain text.
- **Chunking** is `fixed` window + overlap or `heading`-aware; oversize segments are split into
  overlapping windows, never truncated.
- **Retrieval** (`Retriever`) is always tenant-scoped: the vector channel filters on a
  `tenant_id` payload field and the full-text channel relies on the ORM tenant filter, so a
  cross-tenant query returns zero hits. Vector and full-text rankings are fused with RRF (or a
  weighted blend) and reranked by `none` / `llm` (through the gateway) / local `cross_encoder`.
- **Answering** (`answer_question`) passes only sanitised, delimited passages to the model and
  requires numbered citations; a question with no usable evidence is refused *without* calling
  the model. Retrieved text is scanned for indirect prompt injection and neutralised before it
  reaches the prompt.
- REST: `/kb/collections`, `/kb/documents`, `/kb/search`, `/kb/answer` (all tenant-scoped and
  paginated on list routes).

## Evaluation

```
golden set (JSON/JSONL/CSV) ──► runner ──► per-case scores ──► gates A/B/C ──► report
                                   ▲             (retrieval · generation · e2e · trajectory)
                            target (local corpus | RAG service)
```

- **Targets** are interchangeable: the deterministic `LocalCorpusTarget` powers the CI CLI with
  no model or network, and `RagServiceTarget` measures the real retrieval + grounded-answer path
  through the gateway. Metrics only consume `CaseOutcome`, so gate semantics are identical.
- **Suites** (`evals/{name}.yaml`) own the dataset reference, run configuration, baseline and
  every threshold. Nothing about pass/fail is hard-coded in Python; Promptfoo assertions live in
  `evals/promptfoo.yaml`.
- **Gates** are three independent checks — regression vs. baseline (bootstrap 95% CI, skipped
  below `min_sample_size`), absolute floors, and cost/latency ceilings. Failures render a
  human-readable diff naming the metric, value, reference and shortfall.
- **Judge** grading uses the versioned rubric artifact and must clear human calibration
  (Cohen's kappa ≥ 0.6) before it is trusted; results are stored per tenant and judge version.
- **Runs** persist to `eval_datasets` / `eval_runs` / `eval_items`; bad cases carry a
  `failure_type` (retrieval miss, wrong answer, tool failure, turn overflow, unauthorized
  attempt, refusal error) and a trace id. `docs/evaluation-report.md` is generated by
  `scripts/eval_regression.py`.
- REST: `/evals/datasets`, `/evals/runs`, `/evals/runs/{id}/bad-cases`, `/evals/judge/calibration`
  and the online review queue `/evals/online/queue`.

## Observability

```
request → request_id/trace_id → span tree (API → auth → route → retrieve → rerank →
model → tool → memory) → trace_spans (PG) + OTLP (collector/Phoenix)
metrics → /metrics (Prometheus) → Grafana dashboards + alert rules → Alertmanager webhook
```

- Every model span carries the OTel GenAI standard attributes (`gen_ai.*`) plus
  `artifact_hash`, model alias, token usage, cost and cache/fallback flags; custom fields stay
  out of the `gen_ai.*` namespace.
- Prometheus instruments cover HTTP, LLM (latency/tokens/cost/cache), tools, budget ratio and
  empty-recall refusals. `deploy/prometheus/alerts.yml` mirrors the configurable thresholds;
  `deploy/grafana/dashboards/agentforge-overview.json` is provisioned automatically.
- Online evaluation samples live traffic (`online_eval__sample_ratio`), writes a review queue
  and lets a bad interaction be promoted into a golden set in one step.
- Drift detection compares two adjacent windows of query-length/latency distributions;
  `scripts/drift_report.py` writes `docs/drift-report.md`.

## Pipelines

1. **P1 code** — PR → lint/type/test → build → scan/sign/SBOM → push by digest → GitOps
   staging → migration check → canary 5/25/100 with automatic analysis.
2. **P2 behaviour** — PR to `agents/**` or `prompts/**` → schema + prompt compile →
   impact analysis → three gates + trajectory + judge calibration → artifact hash →
   staging slot hot-load → canary → promote/rollback.
3. **P3 evaluation** — offline golden set + synthetic cases; online 1–5% async scoring;
   rolling 4h/24h/7d metrics; bootstrap 95% CI vs baseline.
4. **P4 self-healing** — alert → context (trace/logs/changes/golden signals/history) →
   ≤3 hypotheses → read-only verification → tiered action → verify recovery → postmortem.
5. **P5 data flywheel** — production failures → clustering → human review → synthetic
   cases → golden set → behaviour candidate → back to P2.

## Cross-cutting rules

- Business code never calls a model SDK directly — always through the gateway with a
  model alias.
- Every tool call flows through the MCP gateway: catalog → ACL → OPA param policy →
  execute → audit.
- Long-running flows use Temporal workflows/activities; no bespoke retry/bookmarking.
- Observability uses OTel GenAI semantic-convention attribute names.
- Configuration is layered; no environment differences are hardcoded.
