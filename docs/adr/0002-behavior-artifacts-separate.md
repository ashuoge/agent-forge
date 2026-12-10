# ADR 0002 — Behaviour artifacts are separate from code artifacts

- **Status**: Accepted
- **Context**: Prompts, agent graphs, tool allow-lists, guardrail policies and eval
  suites change far more often than code. Bundling them into the image forces a full
  rebuild/restart for every prompt tweak and couples rollout risk.

## Decision

Treat behavior as its own artifact:

- Source of truth lives in the repo: `agents/{name}/agent.yaml`, `prompts/**`,
  `policies/**`, `evals/**`.
- A compiler validates the spec, resolves `@sha256` prompt references, checks template
  variables/length/banned words/injection self-check, then computes a **deterministic
  `artifact_hash`** over normalized content.
- Versions move through `draft → staging → production → deprecated`; production traffic is
  split across version slots by percentage.
- The runtime loads behaviour **by hash**; responses and traces carry `X-Artifact-Hash`,
  so any answer is traceable to the exact behaviour version.

## Rationale

- Behaviour rollback becomes a pointer swap: ≤30s, no process restart.
- Behaviour canaries are independent of code releases (dual-channel delivery).
- Every response is auditable against the behaviour that produced it.

## Consequences

- Prompts must never be hardcoded in Python; all references go through the compiler.
- A behaviour registry + slot store are required (M10).
- Hash inputs must be canonicalized (stable key order, normalized whitespace) so that a
  no-op recompile yields the same hash.
