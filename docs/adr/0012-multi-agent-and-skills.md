# ADR 0012 — Multi-agent plan/execute/critique and hot-reloadable skills

**Status:** accepted · **Date:** 2026-12-06 · **Scope:** M5

## Context

Composite requests (“query the data, check the policy, summarise”) need decomposition and a
quality gate, and the platform must expose agent-to-agent collaboration without inventing a
second execution path that bypasses tool ACLs or tracing. Skills must be updatable without
restarting the service.

## Decision

1. **One new graph template, not a second runtime.** `plan_execute` is a LangGraph template
   registered next to `react`. The executor reuses the same `ToolGateway`, so ACL, JSON
   Schema validation, policy and the scheduler still apply.
2. **Deterministic planner.** Intent keywords, the agent's tool allow-list and referenced
   skills decide whether a step is a tool call or an LLM sub-task. This makes the
   “data → policy → summary” plan testable and available on the zero-cost local stack; a
   future model-backed planner can slot behind the same `plan()` contract.
3. **Critic returns a structured diff.** Checks are citation coverage, empty answers and
   total tool failure. The executor applies the diff and the graph allows at most two rework
   rounds; after that the run is marked `needs_review` rather than silently accepted.
4. **A2A is persisted and traced.** Every hand-off carries from/to/intent/payload/artifacts,
   is stored in `a2a_messages` for replay, and is mirrored as an `agent` span named
   `a2a planner->executor` in the existing trace tree.
5. **Skills are files with versions.** `skills/<name>.yaml` contains the tool allow-list,
   prompt fragment and examples. `SkillRegistry` caches by mtime, so replacing a file takes
   effect on the next request; agents reference skills in `spec.skills.allow`, which is part
   of the immutable artifact hash.
6. **Agent Cards are derived, never hand-maintained.** `GET /api/v1/a2a/agents/*` renders
   capabilities, skills and the production artifact hash from the agent and its versions.

## Consequences

- The planner's quality is bounded by its keyword rules until a model-backed planner is
  enabled; the API and tests pin the three-step contract either way.
- Citations are a hard requirement when passages are retrieved, so a draft cannot pass the
  critic with uncited evidence.
- Skills are reviewed like code; a version bump is visible in the agent artifact only after
  the agent manifest is recompiled, while the prompt/tool guidance itself hot-reloads.