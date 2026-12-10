# ADR 0010 — MCP mounting, encrypted connection secrets and OPA fallback

- **Status**: Accepted
- **Date**: 2026-12-06
- **Context**: M3 requires external MCP servers (stdio and streamable HTTP) to participate in
  the same authorization, validation, scheduling and audit path as built-in tools. M3 also
  requires tool authorization and parameter constraints to be expressed in OPA/Rego.

## Decision

1. **Mounted tools are ordinary registry rows.** `POST /api/v1/tools/mcp/mount` connects to
   the server, imports each advertised tool as a `ToolContract` with `endpoint_type="mcp"`,
   and stores the connection descriptor under `contract_json["mcp"]`. Names are namespaced
   `server__tool` to avoid collisions; re-mounting the same server updates its rows, while a
   name clash with another server or a built-in returns `409`-style validation rather than
   silently overwriting a contract.

2. **The gateway dispatches, it does not bypass.** MCP calls run inside
   `ToolScheduler.run`, so ACL, JSON-Schema argument validation, retries, timeouts, circuit
   breaking, `tool_invocations` accounting and the audit trail are identical to built-ins.
   Remote `isError` results are raised as `ToolExecutionError`, producing a recorded failure.

3. **Connection secrets are encrypted at rest.** Headers and stdio environment variables can
   contain bearer tokens, so `McpConnection.to_storage()` encrypts both with the governance
   Fernet key; `from_storage()` decrypts just-in-time. Audit rows store the server name and
   tool names, never the credentials.

4. **OPA is authoritative when present; the in-process rules are the safe fallback.** The
   sidecar is queried at `POST /v1/data/agentforge/tools/decision` with the tool, arguments,
   risk level, agent id and HTTP allowlist. OPA denials carry `source="opa"`. If the sidecar
   is slow or unavailable, the mirrored Python rules (`sql_read_only`, `file_path_guard`,
   `http_domain_guard`) run and the decision is marked `source="builtin_fallback"` in the
   audit detail.

   Fail-open-with-fallback was chosen over fail-closed because a sidecar outage would otherwise
   take every tool offline, including read-only calculators and retrieval. The fallback covers
   the same parameter constraints; the only difference is that new Rego rules are not enforced
   until OPA is reachable again.

5. **High-risk tools require an agent identity.** Both the Rego policy and the Python engine
   deny `risk_level=high` calls without `agent_id`, so an interactive test invocation cannot
   exercise a dangerous tool anonymously.

## Consequences

- Adding an MCP server requires no code change: mount it, then allow the namespaced tool in
  an agent manifest.
- Operators can run OPA in compose (`opa` service) or as a sidecar; the backend only needs
  `AGENTFORGE_TOOLS__OPA_URL`.
- A stale OPA bundle is a policy drift risk. The fallback is intentionally limited to the
  mirrored constraints; anything new must be added to both `policies/tool_policy.rego` and
  `app/tools/policy/engine.py`, and the divergence is visible as `policy_source` in audits.