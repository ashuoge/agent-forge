# AgentForge

A platform for building, shipping and operating behaviour-versioned LLM agents.
Behaviour (`agent.yaml` → prompts → policies → evaluation set) is a first-class,
content-addressed artifact that can be promoted, canaried and rolled back in under 30
seconds without restarting the service. Evaluation, tracing, cost accounting, multi-tenancy,
RBAC/ACL, audit, rate limiting and an Agentic SRE loop are built in.

## Screenshots

| Chat | Agents |
| --- | --- |
| ![Chat](docs/screenshots/chat.jpg) | ![Agents](docs/screenshots/agents.jpg) |

| Knowledge | Tools |
| --- | --- |
| ![Knowledge](docs/screenshots/knowledge.jpg) | ![Tools](docs/screenshots/tools.jpg) |

| Evaluation | Traces |
| --- | --- |
| ![Evaluation](docs/screenshots/evaluation.jpg) | ![Traces](docs/screenshots/traces.jpg) |

| Behavior | Admin |
| --- | --- |
| ![Behavior](docs/screenshots/behavior.jpg) | ![Admin](docs/screenshots/admin.jpg) |

## Architecture

```mermaid
flowchart TB
    subgraph Client
        UI[React console]
        SDK[API / SDK clients]
    end

    subgraph Control[Control plane · FastAPI]
        AUTH[Auth · RBAC/ACL · audit]
        BEH[Behaviour registry<br/>agent.yaml → artifact hash]
        EVAL[Evaluation datasets · runs · gates]
        OBS[Traces · cost · metrics]
        SRE[Agentic SRE]
    end

    subgraph Runtime[Agent runtime]
        LG[LangGraph<br/>react / plan_execute]
        MG[Model gateway<br/>aliases · fallback · cache · metering]
        TG[Tool gateway<br/>schema · ACL · retry · circuit breaker]
        RAG[RAG<br/>hybrid retrieval · citations]
    end

    subgraph Data[Data and infrastructure]
        PG[(PostgreSQL)]
        RD[(Redis)]
        QD[(Qdrant)]
        OPA[OPA policy]
        OLL[Ollama / model providers]
        PROM[Prometheus / Alertmanager]
        OTEL[OTel collector]
    end

    UI -->|HTTP + SSE| AUTH
    SDK -->|REST + API key| AUTH
    AUTH --> BEH
    AUTH --> EVAL
    AUTH --> OBS
    AUTH --> SRE
    BEH --> LG
    LG --> MG
    LG --> TG
    LG --> RAG
    MG --> OLL
    TG --> OPA
    RAG --> QD
    AUTH --> PG
    AUTH --> RD
    EVAL --> PG
    OBS --> PROM
    OBS --> OTEL
    SRE --> PROM
    SRE --> PG
```

## Status

Under active development. The core modules below are implemented and run locally; production
hardening (high availability, security review, load testing and operational runbooks) is in progress.

| Module | What ships |
|---|---|
| M1 model gateway | aliases, fallback chain, cache, streaming, metering, per-tenant quotas |
| M2 behaviour artifacts | `agent.yaml` compiler, immutable `artifact_hash`, version history, diff |
| M3 tools | registry, JSON Schema validation, ACL, OPA policy, retry/circuit breaker, audit, MCP mount |
| M4 RAG | collections, ingestion/chunking, hybrid retrieval (dense+BM25, RRF), injection isolation, citations |
| M5 multi-agent | `plan_execute` planner → executor → critic (≤2 rework), A2A log + Agent Cards, hot-reloadable skills |
| M6 evaluation | golden sets, deterministic + calibrated judge, gates, bad-case mining, online sampling, model matrix generator |
| M7 observability | trace spans, Trace Viewer, cost ledger, budgets, drift detection, Prometheus/OTel |
| M8 memory | short-term trimming/isolation, long-term facts with TTL |
| M9 console | 8 pages: Chat, Agents, Knowledge, Tools, Evaluation, Traces, Behavior, Admin |
| M10 release | traffic slots, canary, publish/rollback, audit |
| M11 delivery | Helm chart, Argo CD/Rollouts canary with analysis, digest-pinned GitOps, supply-chain scans |
| M12 Agentic SRE | Alertmanager webhook, context collector, ≤3 hypotheses, OPA L0–L3 gating, dry-run/undo, recovery verification, postmortem drafts, P0–P3 process |

## Quick start (local)

```bash
# 1. stack: Postgres, Redis, Qdrant, Ollama, OPA, backend, frontend, Prometheus/Alertmanager
docker compose -f deploy/docker-compose.yml up -d --build

# 2. pull the default local model once (or point at any OpenAI-compatible endpoint)
docker compose -f deploy/docker-compose.yml exec ollama ollama pull qwen2.5:3b-instruct

# 3. default tenant, users, model aliases, tools, two published agents
docker compose -f deploy/docker-compose.yml exec backend python scripts/seed_dev.py
```

Console: <http://localhost:5173> · API docs: <http://localhost:8000/docs> ·
Prometheus: <http://localhost:9090> · Alertmanager: <http://localhost:9093> ·
Grafana: <http://localhost:3000>

Development logins (`password: agentforge123`): `owner@agentforge.io`, `dev@agentforge.io`, `viewer@agentforge.io`
(tenant `default`).

## Product tour

1. **Chat** — open the seeded `customer-support` agent, ask a question, watch `thought` /
   `tool_call` / `tool_result` / `token` events stream in. Tool cards show policy decisions
   and latency; the KB panel shows retrieved sources.
2. **Agents** — paste `agents/customer-support/agent.yaml`, compile it, inspect the
   content-addressed artifact hash, diff two versions, publish and roll back. Slots rewrite
   takes effect on the next request without a restart.
3. **Tools** — run a test call for `calculator`, toggle ACL for an agent, mount an MCP
   server (stdio or streamable HTTP) and see its tools appear with a `server__tool` prefix.
4. **Evaluation** — run `customer-support-v1`; the gate compares against the pinned baseline,
   lists bad cases, and shows judge calibration. `scripts/drill_prompt_regression.py`
   reproduces a prompt regression (success 60% → 8%, citations 60% → 0%) and exits non-zero.
5. **Traces** — open a trace and see the span tree (agent, gen_ai, tool, rag, system), token
   and cost per span, and the A2A hand-offs from a `plan_execute` run.
6. **Multi-agent** — `agents/multi-agent/agent.yaml` uses `graph: plan_execute`. A composite
   request (“query the data, check the policy, summarise”) plans ≥3 steps; the critic rejects
   an uncited draft and the executor reworks it. Every hand-off is replayable via
   `GET /api/v1/a2a/traces/{trace_id}` and visible as `a2a planner->executor` spans.
7. **Agentic SRE** — run `python scripts/drill_sre.py` (host, with the stack up). It
   publishes a bad version, fires an Alertmanager payload, triages, auto-rolls back the
   previous behaviour version and drafts a postmortem. L3 actions are denied and ticketed;
   every L2 action has a dry-run, audit id and undo.
8. **Admin** — tenant budgets, users/roles, API keys and the audit CSV export.

## Verification

Run from the repository root:

```bash
# backend: 204 tests + lint
cd backend
.venv/bin/python -m pytest -o addopts="" -q
.venv/bin/ruff check . ../scripts
.venv/bin/ruff format --check . ../scripts

# frontend: typecheck + production build
cd ../frontend
npm run build

# E2E against the running preview + seeded stack
# (E2E_CHANNEL=chrome uses the installed Chrome instead of the managed Chromium)
E2E_CHANNEL=chrome npx playwright test

# delivery: helm lint + render for all overlays
helm lint deploy/helm/agentforge -f deploy/helm/agentforge/values-prod.yaml
helm template af deploy/helm/agentforge -f deploy/helm/agentforge/values-prod.yaml >/dev/null
```

Measured on the seeded local stack (MacBook, macOS):

| Check | Result |
|---|---|
| Backend test suite | **204 passed** |
| Frontend production build | `tsc --noEmit` + Vite build pass (252 kB JS) |
| Playwright E2E | 4 passed (login, agents, tools, traces) |
| Tool-call path (auth → ACL → OPA → schema → audit) | **492 QPS**, 0% errors, p50 38 ms / p95 58 ms / p99 71 ms (`scripts/loadtest.py --requests 500 --concurrency 20 --min-qps 10`) |
| Behaviour rollback | slot rewrite, next request uses the previous artifact; no restart |
| SRE P1 drill | alert → triage → L2 rollback in **28 ms** (`scripts/drill_sre.py`) |
| Prompt regression drill | success 0.60 → 0.08, citation accuracy 0.60 → 0.00, gate **BLOCKED** |

The load test covers the zero-model tool path; chat throughput depends on the configured
model provider. `scripts/loadtest.py` never reports a model number it did not measure.

## Model matrix

`python scripts/model_matrix.py` runs the same golden set through every alias and writes
[`docs/model-matrix.md`](docs/model-matrix.md) with lexical hit rate, p50/p95 latency, tokens
and cost. It requires reachable providers; unavailable aliases are recorded as
`unavailable` rather than guessed. Start Ollama / set `models.openai.base_url` and re-run to
populate it.

## Documentation

- [Architecture](docs/architecture.md) · [API reference](docs/api-reference.md)
- [Runbook](docs/runbook.md) · [Incident process](docs/incident-process.md)
- [Evaluation report](docs/evaluation-report.md) · [Model matrix](docs/model-matrix.md)
- [Postmortem 0001 — tool cascade](docs/postmortems/0001-tool-cascade-timeout.md)
- [Postmortem 0002 — prompt regression](docs/postmortems/0002-prompt-hallucination-regression.md)
- ADRs: [runtime](docs/adr/0005-agent-runtime-react-protocol.md),
  [artifacts](docs/adr/0006-behavior-artifact-hash-and-rollback.md),
  [RAG](docs/adr/0007-rag-hybrid-retrieval-and-injection-isolation.md),
  [evaluation gates](docs/adr/0008-evaluation-gates-and-judge-calibration.md),
  [delivery](docs/adr/0009-delivery-pipeline-and-canary.md),
  [MCP/OPA](docs/adr/0010-mcp-mounting-and-opa-fallback.md),
  [SRE gating](docs/adr/0011-agentic-sre-action-gating.md),
  [multi-agent/skills](docs/adr/0012-multi-agent-and-skills.md)

## Repository layout

```
backend/app        FastAPI app: api/, runtime/, gateway/, tools/, rag/, evals/,
                   behavior/, observability/, governance/, sre/, multiagent/
backend/tests      pytest suite (unit + ASGI integration)
backend/alembic    migrations (single head, destructive-DDL check in scripts/)
frontend/src       React console (custom SSE parser, no client SDK)
agents/            checked-in agent.yaml manifests
prompts/           system prompts referenced by content hash
policies/          Rego policies (guardrails, tool policy, SRE L0–L3)
skills/            versioned skill YAML (tools + prompt fragment + examples)
evals/             golden datasets, suites, baselines, judge calibration
deploy/            Dockerfiles, compose, Helm, Argo CD/Rollouts, K8s manifests
scripts/           seed, loadtest, model matrix, SRE + prompt drills, migration guard
```

## Operational notes

- **Behaviour rollback ≤30 s**: slots are rows; rollback rewrites them, so the next request
  resolves the previous artifact. No pod restart, no cache flush.
- **OPA is the boundary**: tool decisions use `policies/tool_policy.rego`; SRE uses
  `policies/sre_actions.rego`. Both have in-process mirrors for local/test runs; when OPA is
  unreachable the decision is marked `builtin_fallback` and unknown actions stay denied.
- **Sandbox rules**: file access is root-confined, SQL is read-only with an allow-list,
  HTTP tools have domain allow-lists, and Kubernetes actions are opt-in
  (`sre.kubernetes_enabled=true` + `kubectl`); without it they become tickets, never fake
  successes.
- **Delivery**: `deploy/helm/agentforge` (3 overlays) + `deploy/argo` Argo Rollouts canary
  (5% → 25% → 100%, analysis: error rate <2%, p95 <2.5 s, cost/request <$0.05). Images are
  digest-pinned by the release workflow; migrations run before the rollout and a destructive
  DDL gate blocks `DROP`/`ALTER ... DROP` without an explicit override.
- **Known local limitation**: the model matrix needs a reachable Ollama/OpenAI endpoint; the
  repository ships the generator and an honest "unavailable" matrix from a run without one.

## License

Internal reference implementation for the AgentForge specification.