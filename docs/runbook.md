# AgentForge runbook

Every alert below is defined in `deploy/prometheus/alerts.yml` and links to the matching
section. The goal of each section is the same: **locate the cause within five minutes**, then
mitigate and escalate.

First-response toolbox:

```bash
curl -s localhost:8000/healthz | jq        # liveness
curl -s localhost:8000/readyz | jq         # dependency readiness (PG/Redis/Qdrant)
curl -s localhost:8000/metrics | rg agentforge_
# Trace Viewer:  http://localhost:5173/traces
# Grafana:       http://localhost:3000/d/agentforge-overview
# Prometheus:    http://localhost:9090/alerts
# Behavior slots: GET /api/v1/agents/{id}/slots
```

## 1. High error rate

**Symptom** — `AgentForgeHighErrorRate`, 5xx share > 5% for one minute.

1. `curl -s localhost:8000/readyz | jq` — a red dependency explains most 5xx bursts.
2. `curl -s localhost:8000/metrics | rg 'http_requests_total'` — which route/status dominates?
3. Open the Trace Viewer and filter by error status; read the failing span's `error` attribute.
4. Compare with the last behaviour release: `GET /api/v1/agents/{id}/slots` and the audit log
   (`/api/v1/admin/audit?action=behavior.release`).
5. **Mitigate** — roll the behaviour slot back (`POST .../rollback`) in <30s; if a dependency is
   down, degrade (disable rerank, serve cached answers) rather than returning 500.
6. **Escalate** — P1 if availability SLO burn > 5%/h.

## 2. High latency

**Symptom** — `AgentForgeHighLatencyP95`, p95 > 5s.

1. Check the model channel first: `agentforge_llm_latency_ms` by alias/model.
2. Look at retrieval: is rerank enabled and the cross-encoder cold? `POST /kb/search` timing.
3. Inspect a slow trace; compare `gen_ai.usage.input_tokens` with normal — a context-budget
   regression or a runaway tool output is the usual cause (`agentforge.context_trim` attributes).
4. **Mitigate** — switch the agent alias to the cheaper/faster model, disable rerank, or reduce
   `top_k`; roll back the behaviour version if the change is recent.
5. **Escalate** — P1 if p95 > 5s for 15 minutes.

## 3. Budget exhaustion

**Symptom** — `AgentForgeBudgetNearLimit` (>80%) or HTTP 429 `quota_exceeded`.

1. `GET /api/v1/observability/cost/budget` — which scope (daily/monthly), what ratio.
2. `GET /api/v1/observability/cost?dimension=model` — top spender.
3. Check for a retry storm: `rate(agentforge_llm_calls_total[5m])` versus request rate.
4. **Mitigate** — raise the tenant budget (audited) or route to the zero-cost local alias; the
   hard limit is intentional and must not be bypassed silently.
5. **Escalate** — P2; finance owns increases above plan.

## 4. Tool failure cascade

**Symptom** — `AgentForgeToolFailureRate` > 20%.

1. `agentforge_tool_calls_total` by tool/status — which tool is failing?
2. Check the scheduler circuit breaker: repeated failures put a tool in cooldown and calls fail
   fast for 10s (`app/tools/scheduler.py`).
3. Call the tool directly from the Tools page ("试调用") to see the upstream error.
4. **Mitigate** — disable the tool in the agent's allow-list (behaviour release) or fix the
   upstream; do not remove the breaker.
5. **Escalate** — P2; P1 if the failing tool is on the critical path for all agents.

## 5. Empty recall

**Symptom** — `AgentForgeEmptyRecallSpike`; grounded answers increasingly refuse.

1. `POST /kb/search` with a known question — are chunks returned? What scores?
2. Check ingestion status: `GET /kb/collections/{id}/documents` for `failed` rows and reindex.
3. Check embedding dimensions/model registration and Qdrant readiness in `/readyz`.
4. If only rerank is broken, disable rerank and compare recall in the Eval page.
5. **Escalate** — P2; quality regression, not availability.

## 6. Cost spike

**Symptom** — `AgentForgeCostIncrease`, spend > 20% above one hour ago.

1. `GET /api/v1/observability/cost?dimension=agent` and `?dimension=model`.
2. Compare token usage per request (`agentforge_llm_tokens_total` rate / request rate).
3. Look for a prompt/context regression in recent behaviour releases (`artifact_hash` change).
4. **Mitigate** — route the alias to the local model, reduce `max_tokens`, roll back behaviour.
5. **Escalate** — P2.

## Incident levels

| Level | Definition | Response | Escalation |
| --- | --- | --- | --- |
| P0 | Full outage or data loss | immediate | on-call lead + owner |
| P1 | Availability SLO burn > 5%/h | 15 min | on-call lead |
| P2 | Quality/cost degradation, no outage | 1 h | team channel |
| P3 | Single tenant/tool annoyance | next business day | backlog |

Behaviour rollback is the standard first mitigation for prompt/tool changes because it is a
hot slot switch (no restart, ≤30s). Every automatic SRE action is OPA-gated and audited; L3
actions (schema/config/policy/data changes) are never automated — they produce a ticket.