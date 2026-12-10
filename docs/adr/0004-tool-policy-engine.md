# ADR 0004 — Tool policy as an OPA-style stage in the tool gateway

- **Status**: Accepted
- **Context**: Hard constraint §11.3 requires that *every* tool invocation passes, in
  order, the tool catalogue, an authorization check, a parameter-level policy gate, an
  execution stage and an audit write — missing any one link is an error. Parameter-level
  constraints (e.g. "SQL must be read-only", "the path must stay inside the sandbox",
  "the domain must be allow-listed") are policy, not validation: they encode *what the
  caller is permitted to do*, and they must be evaluated uniformly for in-process
  callers, the HTTP API and the MCP server.

## Decision

- The policy gate is a dedicated stage in `ToolGateway.invoke`, evaluated **after** the
  ACL (agent × tool authorization) and **before** argument validation and execution.
- Rules implement a single contract, `PolicyRule = (tool_name, args, settings) ->
  PolicyDecision | None`. A rule returns `None` to abstain, or a decision with a
  `rule` name and a human-readable `reason`. The **first denial wins**; when no rule
  denies, the engine returns `default_allow` (carrying the tool's `risk_level`).
- The decision — allow or deny — is recorded on the tool invocation and in the immutable
  audit log, so denials are visible even though they never reach the tool body.
- The shipped rule set is expressed against `(subject, tool, arguments)` and mirrors the
  shape a Rego policy will use. The default engine is the in-process implementation;
  the Rego/OPA sidecar is wired in at Step 15 behind the same interface, so the gateway
  does not change when it lands.
- A denial is surfaced as `403 policy_denied`; an ACL denial is `403 tool_forbidden`.
  Both write an audit row first (the "attempt" must leave a trace), then raise.

## Rationale

- Keeping policy out of the tool bodies means a new tool inherits the gate for free and
  cannot forget it.
- A pure, side-effect-free rule signature is trivially unit-testable (allow / deny /
  parameter-level branches) and also compilable to Rego.
- Fail-closed defaults: an empty allow-list denies every host/table, matching the
  principle that reaching an external resource is opt-in.

## Consequences

- Rules receive the full `Settings`, so constraints that depend on tenant- or
  deployment-level configuration (allow-lists, sandbox roots) live in one place.
- Denials are attributed by `rule` name, which makes audit queries and metrics
  ("which constraint fires most?") straightforward.
- Until the OPA sidecar exists, Rego-only features (policy bundles, distribution,
  decision logs) are out of scope; the interface is what is frozen, not the interpreter.
