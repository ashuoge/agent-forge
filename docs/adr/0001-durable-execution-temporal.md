# ADR 0001 — Durable execution via Temporal

- **Status**: Accepted
- **Context**: Agent runs are long-lived, multi-step and tool-heavy. They need reliable
  retries, per-step timeouts, compensation and resume-after-disconnect. The spec forbids
  hand-rolled retry/bookmarking logic and lists Temporal as the durable-execution engine
  with Restate/Inngest as lightweight alternatives.

## Decision

Use **Temporal** as the durable execution engine. Each agent run is a workflow; every
LangGraph node is an activity. Sessions persist `temporal_run_id`, so a dropped SSE
connection can be resumed by replaying the workflow history.

## Rationale

- Mature Python SDK, deterministic replay, first-class timers/signals/child workflows.
- Self-hostable (`temporalio/auto-setup`) which fits the "runs locally via Compose"
  requirement without a managed service.
- Activity model maps cleanly onto LangGraph nodes and MCP tool invocations.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Restate | Lighter, but smaller ecosystem and less familiar operational story. |
| Inngest | Excellent DX, but the self-hostable OSS path is less mature than Temporal. |
| Celery + DB state | The spec explicitly disallows self-rolled retry/断点 logic. |

## Consequences

- Compose/Helm must run the Temporal server (dev uses the in-memory `auto-setup` image).
- Local development can fall back to an in-process runner when `TEMPORAL_HOST` is unset,
  so the zero-dependency offline path still works; production always uses Temporal.
