# Incident process — Agentic SRE

This document describes how AgentForge turns an alert into a reviewed postmortem. The
machine path is implemented by `app/sre/*`; the human path is what keeps it honest.

## Severity and response

| Level | Definition | Response target | Escalation |
|---|---|---|---|
| P0 | Full outage or data loss | immediate | on-call lead + service owner |
| P1 | Availability SLO burn > 5%/h | 15 min | on-call lead |
| P2 | Quality/cost degradation, no outage | 1 h | team channel |
| P3 | Single tenant or tool annoyance | next business day | backlog |

Alertmanager `severity` labels map to these levels (`critical/page → P0/P1`,
`warning/ticket → P2`, `info → P3`). A label of `P0`–`P3` wins if present.

## Automated loop

1. **Ingest** — `POST /api/v1/observability/alerts` creates an `Alert` and an
   `SreIncident`, then runs triage synchronously (bounded queries).
2. **Collect (L0)** — traces/errors, golden signals (error rate, p95, tool failure rate,
   cost, budget), audit-log changes from the last `sre.lookback_hours`, similar incidents.
3. **Hypothesize** — at most `sre.max_hypotheses` (default 3) root-cause candidates, each
   with evidence references and a read-only verification step.
4. **Authorize (OPA)** — `policies/sre_actions.rego` classifies each action:
   - L0 read-only diagnostics: automatic.
   - L1 suggestions: automatic, never executed.
   - L2 low-risk (restart pod, scale replicas, disable flag, roll back behaviour artifact,
     shift traffic): automatic only when the blast radius is a single service, a rollback
     point exists and the daily quota is not exhausted.
   - L3 (config/schema/policy/data changes): **denied**, ticket only.
5. **Act** — L2 actions record a dry-run plan, an audit entry and an undo payload. The
   default automatic remediation is a hot behaviour rollback (slot rewrite, no restart).
6. **Verify** — compare SLIs before and after; the incident becomes `mitigated` only when
   error rate and p95 are back under the configured thresholds.
7. **Review** — generate the postmortem draft (timeline, impact, hypotheses, actions,
   improvements with owner + deadline), fill the owners, then archive.

## Operator API

```bash
# list incidents
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sre/incidents

# dry run a rollback (no state change)
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"rollback_behavior","dry_run":true}' \
  localhost:8000/api/v1/sre/incidents/$ID/actions

# execute, verify, draft and archive
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"rollback_behavior"}' localhost:8000/api/v1/sre/incidents/$ID/actions
curl -X POST -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sre/incidents/$ID/recover
curl -X POST -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/sre/incidents/$ID/postmortem
curl -X POST -H "Authorization: Bearer $TOKEN" \
  localhost:8000/api/v1/sre/incidents/$ID/postmortem/archive
```

An executed action returns `action_id`; undo it with
`POST /api/v1/sre/actions/{action_id}/undo`. Kubernetes actions require
`sre.kubernetes_enabled=true` and a working `kubectl` context; without it they are
recorded as `ticket_required` instead of pretending to run.

## P1 drill

1. Break a test agent (publish a prompt that fails the golden set, or make a tool time out).
2. Fire `AgentForgeHighErrorRate` / `AgentForgeToolFailureRate` through Alertmanager (or
   POST the equivalent payload to the webhook).
3. Confirm triage produced ≤3 hypotheses with evidence.
4. Execute `rollback_behavior`, verify recovery and record the time to mitigate.
5. Archive the postmortem; the target is alert → locate → rollback ≤ 15 minutes.