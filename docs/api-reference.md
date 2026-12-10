# API Reference

The FastAPI application serves REST under `/api/v1` plus the operational endpoints
`/healthz`, `/readyz` and `/metrics`. The generated OpenAPI document is available at
`/openapi.json` and browsable at `/docs`.

## Conventions

- **Authentication** — send `Authorization: Bearer <JWT>` (from `POST /api/v1/auth/login`)
  or `X-API-Key: <key>`. JWTs carry the tenant, role and user identity.
- **Errors** — every non-2xx response has the body
  `{"code": "...", "message": "...", "details": ..., "request_id": "..."}`.
- **Pagination** — list endpoints return `{"items": [...], "total": N, "page": 1, "size": 20}`
  and accept `page` / `size` query parameters.
- **Tracing** — every response carries `X-Request-ID`; chat responses also carry
  `X-Artifact-Hash`, the behaviour-artifact identity that served the turn.

## Auth

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/auth/login` | public | Exchange email/password/tenant for a JWT |
| POST | `/api/v1/auth/api-keys` | `admin:write` | Create an API key (raw key shown once) |
| GET | `/api/v1/auth/me` | authenticated | Current caller identity |

## Agents (behaviour artifacts, M10)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/agents` | `agent:write` | Compile `agent.yaml` and register an immutable version |
| POST | `/api/v1/agents/scaffold` | `agent:write` | Draft a validated `agent.yaml` from a description |
| GET | `/api/v1/agents` | `agent:read` | List agents |
| GET | `/api/v1/agents/{id}` | `agent:read` | Get one agent |
| GET | `/api/v1/agents/{id}/versions` | `agent:read` | List behaviour versions |
| GET | `/api/v1/agents/{id}/versions/{version_id}` | `agent:read` | Get one version |
| GET | `/api/v1/agents/{id}/diff?from_version=&to_version=` | `agent:read` | Structured version diff |
| POST | `/api/v1/agents/{id}/publish` | `behavior:write` | Promote a version to staging/production |
| POST | `/api/v1/agents/{id}/rollback` | `behavior:write` | Re-point an environment slot (hot, no restart) |
| POST | `/api/v1/agents/{id}/versions/{version_id}/release` | `behavior:write` | Run the eval gate and optionally promote |
| GET | `/api/v1/agents/{id}/slots` | `agent:read` | List traffic slots |
| PUT | `/api/v1/agents/{id}/slots` | `behavior:write` | Replace traffic slots for an environment |

`scaffold` writes the generated system prompt to `prompts/generated/` and returns the
manifest plus its artifact hash; the manifest is not registered until `POST /agents`.

## Chat sessions (M2)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/sessions` | `agent:write` | Create a session bound to an agent/version |
| GET | `/api/v1/sessions` | `agent:read` | List sessions |
| GET | `/api/v1/sessions/{id}` | `agent:read` | Session with transcript |
| POST | `/api/v1/sessions/{id}/messages` | `agent:invoke` | Send a turn; reply is an SSE stream |

### SSE events

`POST /api/v1/sessions/{id}/messages` returns `text/event-stream` with frames
`event: <type>` + `data: <json>`. Types:

| Event | Data | Meaning |
|---|---|---|
| `thought` | `{text}` | The model's reasoning for the next action |
| `tool_call` | `{tool, args}` | A tool is about to run |
| `tool_result` | `{tool, status, output, error}` | Tool outcome (`status` ∈ success/failed/timeout/blocked) |
| `token` | `{text}` | Final answer content |
| `error` | `{code, message}` | Terminal error (`timeout`, `max_turns_exceeded`, `loop_detected`, ...) |
| `done` | `RunResult` | Terminal summary: session/run ids, status, turns, tokens, cost, artifact hash, trace id |

## Tools (M3)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/v1/tools` | `tool:read` | List the registry |
| POST | `/api/v1/tools/sync` | `tool:write` | Register/refresh built-in tools |
| GET | `/api/v1/tools/mcp` | `tool:read` | List mounted MCP servers |
| POST | `/api/v1/tools/mcp/mount` | `tool:write` | Mount a stdio/streamable-HTTP MCP server |
| DELETE | `/api/v1/tools/mcp/{server}` | `tool:write` | Unmount a server and remove its tools |
| GET | `/api/v1/tools/{id}` | `tool:read` | Get one tool contract |
| PATCH | `/api/v1/tools/{id}` | `tool:write` | Enable/disable a tool |
| POST | `/api/v1/tools/{id}/test` | `tool:write` | Invoke a tool (optional agent ACL enforcement) |
| GET | `/api/v1/tools/{id}/acl` | `tool:read` | List ACL grants |
| PUT | `/api/v1/tools/{id}/acl` | `tool:write` | Grant/revoke an agent |

Mounted MCP tools are stored as registry rows with `endpoint_type="mcp"` and namespaced
`server__tool`; they flow through the same ACL, policy, schema validation, scheduler and
audit path as built-ins. Tool policy is evaluated in OPA when `AGENTFORGE_TOOLS__OPA_URL` is
set (`policies/tool_policy.rego`), otherwise by the mirrored in-process rules.

## Knowledge base (M4)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/kb/collections` | `kb:write` | Create a collection |
| GET | `/api/v1/kb/collections` | `kb:read` | List collections |
| GET | `/api/v1/kb/collections/{id}` | `kb:read` | Get a collection |
| DELETE | `/api/v1/kb/collections/{id}` | `kb:write` | Delete a collection |
| POST | `/api/v1/kb/collections/{id}/documents` | `kb:write` | Multipart upload; ingestion runs in background |
| GET | `/api/v1/kb/collections/{id}/documents` | `kb:read` | List documents |
| GET | `/api/v1/kb/documents/{id}` | `kb:read` | Get a document and its ingestion status |
| POST | `/api/v1/kb/documents/{id}/reindex?force=` | `kb:write` | Resume or force ingestion |
| GET | `/api/v1/kb/documents/{id}/chunks?limit=` | `kb:read` | Chunk preview |
| DELETE | `/api/v1/kb/documents/{id}` | `kb:write` | Delete a document |
| POST | `/api/v1/kb/search` | `kb:read` | Retrieval debug: fused hits, channels, injections |
| POST | `/api/v1/kb/answer` | `kb:read` | Grounded answer with numbered citations |

## Evaluation (M6)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/evals/datasets` | `eval:run` | Import a golden set (JSON/JSONL/CSV) |
| GET | `/api/v1/evals/datasets` | `eval:read` | List datasets |
| POST | `/api/v1/evals/runs` | `eval:run` | Trigger an asynchronous run |
| GET | `/api/v1/evals/runs` | `eval:read` | List runs |
| GET | `/api/v1/evals/runs/{id}` | `eval:read` | Run metrics and gate results |
| GET | `/api/v1/evals/runs/{id}/bad-cases` | `eval:read` | Failed cases with attribution |
| GET | `/api/v1/evals/judge/calibration` | `eval:read` | Cohen's kappa for the judge |
| GET | `/api/v1/evals/online/queue` | `eval:read` | Sampled live interactions |
| POST | `/api/v1/evals/online/{sample_id}/promote` | `eval:run` | Promote a sample to a golden set |

## Traces & observability (M7)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/v1/traces?hours=&limit=` | `trace:read` | Recent traces |
| GET | `/api/v1/traces/{trace_id}` | `trace:read` | Span list and tree |
| GET | `/api/v1/observability/cost?dimension=&days=` | `cost:read` | Totals and breakdown |
| GET | `/api/v1/observability/cost/budget` | `cost:read` | Current budget usage ratio |
| POST | `/api/v1/observability/drift` | `trace:read` | Compare sample distributions |

## Memory (M2)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/memory` | `session:write` | Remember a user fact |
| GET | `/api/v1/memory` | `session:read` | Recall user facts |
| DELETE | `/api/v1/memory/{fact_id}` | `session:write` | Forget a fact |

## Admin (M8/M9)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/v1/admin/audit?action=&result=&page=&size=` | `admin:read` | Audit trail |
| GET | `/api/v1/admin/audit/export` | `admin:read` | CSV export (append-only table) |
| GET | `/api/v1/admin/users` | `admin:read` | Tenant members |
| PATCH | `/api/v1/admin/users/{id}` | `admin:write` | Change role/status |
| GET | `/api/v1/admin/api-keys` | `admin:read` | API keys (hashes never returned) |
| GET | `/api/v1/admin/tenant` | `admin:read` | Tenant profile, daily/monthly budget usage |

## Skills and A2A (M5)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| GET | `/api/v1/skills` | `agent:read` | List skills (tool bundle + prompt fragment + examples + version) |
| GET | `/api/v1/skills/{name}` | `agent:read` | One skill |
| GET | `/api/v1/a2a/agents` | `agent:read` | Discover Agent Cards |
| GET | `/api/v1/a2a/agents/{name}/card` | `agent:read` | Agent Card (capabilities + skills + artifact hash) |
| GET | `/api/v1/a2a/traces/{trace_id}` | `trace:read` | Replay the planner/executor/critic hand-offs |

Agents with `spec.graph: plan_execute` use the planner → executor → critic graph. The
planner emits at least three steps for composite requests, the executor calls tools through
the normal gateway, and the critic returns a structured diff that triggers at most two
rework rounds. Each hand-off is written to `a2a_messages` and mirrored as an `a2a x->y`
trace span, so the Trace Viewer replays the collaboration.

Skills live in `skills/<name>.yaml` and are hot-reloaded by mtime; agents reference them
with `spec.skills.allow`. Bumping a skill's `metadata.version` affects the next request
without restarting the service.

## Agentic SRE (M12)

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | `/api/v1/observability/alerts` | webhook token (when configured) | Alertmanager webhook → incident + triage |
| GET | `/api/v1/sre/incidents?status=&severity=&page=&size=` | `sre:read` | List incidents |
| GET | `/api/v1/sre/incidents/{id}` | `sre:read` | Context, hypotheses, timeline and postmortem |
| GET | `/api/v1/sre/incidents/{id}/actions` | `sre:read` | Actions recorded for the incident |
| POST | `/api/v1/sre/incidents/{id}/diagnose` | `sre:diagnose` | Re-collect context / regenerate hypotheses (L0) |
| POST | `/api/v1/sre/incidents/{id}/actions` | `sre:write` | OPA-gated L0–L3 action (`dry_run` supported) |
| POST | `/api/v1/sre/actions/{action_id}/undo` | `sre:write` | Undo an executed reversible action |
| POST | `/api/v1/sre/incidents/{id}/recover` | `sre:write` | Compare SLIs before/after and mark recovery |
| POST | `/api/v1/sre/incidents/{id}/postmortem` | `sre:write` | Generate the postmortem draft |
| POST | `/api/v1/sre/incidents/{id}/postmortem/archive` | `sre:write` | Archive a reviewed postmortem |

The webhook accepts Alertmanager v4 payloads. Tenant resolution order:
`labels.tenant_id` → `labels.tenant` → `sre.tenant` → the only tenant in the database.
When `sre.webhook_token` is set, callers must send `X-Alertmanager-Token`.

Action levels are enforced by `policies/sre_actions.rego` (or its in-process mirror at
`/v1/data/agentforge/sre/decision`): L0 read-only auto, L1 suggestions only, L2 low-risk
auto only with a single-service blast radius + rollback point + daily quota, L3 denied and
ticketed. Every decision, dry-run, execution and undo is written to `audit_logs`.

## Operational endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness |
| GET | `/readyz` | Readiness (Postgres/Redis/Qdrant checks) |
| GET | `/metrics` | Prometheus exposition |