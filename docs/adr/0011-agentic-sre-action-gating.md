# ADR 0011 — Agentic SRE action gating and fail-closed fallback

**Status:** accepted · **Date:** 2026-12-06 · **Scope:** M12

## Context

The SRE agent can diagnose incidents and, for a narrow set of actions, remediate without
a human. The spec requires the authorization boundary to be a policy engine, not a prompt:
L3 changes must always be denied, L2 actions need a single-service blast radius, a rollback
point and a daily quota, and every decision/execution must be auditable and reversible.

## Decision

1. **OPA is the authority.** `policies/sre_actions.rego` classifies actions into L0–L3 and
   returns `{allow, level, execute, ticket, rule, reason}`. The backend calls
   `POST /v1/data/agentforge/sre/decision`.
2. **A Python mirror keeps local runs and outages safe.** `SreApprover` implements the same
   table. When OPA is unreachable, `OpaSreApprover` falls back to the mirror and marks the
   decision `source=builtin_fallback`; the audit trail records the degraded source.
   Unknown actions are denied (L3, ticket) — the fallback never widens permissions.
3. **Execution is separate from authorization.** `ActionRunner` only acts after an allowing
   decision. It records a dry-run plan, the executed action, and an undo payload in
   `sre_actions` + `audit_logs`.
4. **Behaviour rollback and traffic shift are in-process** slot rewrites (`SlotService`),
   so mitigation does not restart the service and undo is a second slot rewrite.
5. **Kubernetes actions are opt-in.** `restart_pod`/`scale_replicas`/`disable_feature_flag`
   run only when `sre.kubernetes_enabled=true` and `kubectl` is available; otherwise the
   result is `ticket_required`, never a fabricated success.
6. **Recovery is measured, not asserted.** After an action the service compares the
   before/after SLI snapshot (error rate, p95, tool failure rate, cost) against the
   configured alert thresholds and only then marks the incident mitigated.

## Consequences

- The policy bundle is versioned with the code; changing it is a reviewed commit.
- The mirror must be kept in sync with the Rego file (tests cover both paths).
- Local and test environments work without an OPA sidecar, while Docker Compose wires OPA
  in local development; Helm deployments can point `sre.opaUrl` at an OPA service.
- Every automatic action has an audit id, an undo path where meaningful, and counts against
  a per-tenant daily quota.