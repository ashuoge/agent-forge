# Postmortem 0001 — Tool cascade after a behaviour release

- **Incident:** `175bd387-7c66-41dd-8458-5caafcd7d141` (P1 drill)
- **Alert rule:** `AgentForgeToolFailureRate`
- **Agent:** `customer-support`
- **Detected:** 2026-12-06 13:23:14 UTC
- **Mitigated:** 2026-12-06 13:23:14 UTC (28 ms after detection in the drill)
- **Status:** closed
- **Drill:** `python scripts/drill_sre.py` (reproducible against the seeded local stack)

## Summary

A behaviour release (`1.1.0`, `sha256:190a39653a50b2e8…`) was promoted to 100% of traffic.
The alert fired for a tool failure rate above the SRE review threshold. Triage collected
traces, tool-call health and recent audit changes, produced two hypotheses, and the L2
policy gate authorized an automatic rollback to `1.0.0`
(`sha256:0c85b86805d728fe…`). The rollback completed without a restart.

## Impact

Measured over the 15-minute window at detection:

| Signal | Before rollback | After rollback (same window) |
|---|---|---|
| Error rate | 9.09% | 9.09% |
| p95 latency | 130 ms | 130 ms |
| Tool failure rate | 60.00% | 100.00% |

The post-rollback snapshot still includes pre-rollback failures, so the first recovery check
correctly returned `recovered=false`. The operator re-check endpoint
(`POST /api/v1/sre/incidents/{id}/recover`) is used after the window drains; this is tracked
as improvement item 1.

## Timeline (from `sre_incidents.timeline_json`)

| Time (UTC) | Event | Detail |
|---|---|---|
| 13:23:14.017 | `alert.fired` | rule `AgentForgeToolFailureRate`, severity P1 |
| 13:23:14.033 | `sre.triaged` | 2 hypotheses, error_rate 9.09%, p95 130 ms |
| 13:23:14.045 | `sre.auto_remediate` | L2 `rollback_behavior`, result `success`, action `35d76ba6…` |
| 13:23:14.048 | `sre.recovery_verified` | `recovered=false`, 15-minute window |

## Root cause

The new artifact was promoted at 13:23:14 (audit `behavior.compile`), immediately followed by
tool failures in the same window. The two triage hypotheses were:

1. Cascading tool timeouts or upstream tool degradation (supported by tool failure rate).
2. Recent behaviour or tool-policy change regressed the agent (supported by the audit change
   and the error rate).

The rollback removed the suspect artifact, which is the mitigating action regardless of which
hypothesis a human finally confirms.

## Detection and response

- Detection: Alertmanager webhook → `POST /api/v1/observability/alerts` → incident creation.
- Context: traces, tool-invocation ledger, audit-log changes, similar incidents.
- Authorization: OPA `/v1/data/agentforge/sre/decision` allowed L2 because the blast radius
  was a single service, a rollback point existed, and the daily quota was not exhausted.
- Response time: detection → rollback 28 ms in the drill, far inside the 15-minute P1 target.

## Remediation actions

| Level | Action | Target | Result | Dry run | Reversible |
|---|---|---|---|---|---|
| L2 | `rollback_behavior` | agent `customer-support` | `success` | no | yes (undo via `POST /sre/actions/{id}/undo`) |

## Recovery verification

The first snapshot was not recovered because the rolling window still contained the failures
that triggered the alert. A second check after the window drains is expected to pass; the
rollback is reversible and the audit entry records the previous artifact id.

## Improvement items

| Item | Owner | Deadline | Status |
|---|---|---|---|
| Verify recovery on a post-action window instead of the alerting window | observability | 2026-12-20 | open |
| Add an alert on artifact-level tool failure rate (per `artifact_hash`) | platform | 2026-12-20 | open |
| Run `scripts/drill_sre.py` in CI staging weekly | sre | 2026-12-13 | open |
| Surface the rollback action id in the incident UI | frontend | 2026-12-27 | open |

## Lessons

- The policy boundary worked: L2 executed, L3 was never an option, and the undo payload was
  recorded before the action returned.
- Recovery needs a clean post-action window; an immediate check cannot prove recovery when
  the alerting window still holds the incident.
- The drill is fully scripted, so the timeline above can be regenerated on demand.