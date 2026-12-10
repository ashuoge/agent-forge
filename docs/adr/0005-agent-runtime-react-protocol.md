# ADR 0005 — A provider-agnostic ReAct loop with a JSON action protocol

- **Status**: Accepted
- **Context**: M2 must run a tool-using agent loop (reason → call → observe → answer)
  while (a) keeping the platform runnable on the zero-cost local Ollama path, (b) routing
  *every* model call through the M1 gateway by alias, and (c) surviving disconnects.
  Native function-calling is not uniformly supported by local models, and the runtime must
  not depend on a specific provider's tool-call wire format.

## Decision

- **Graph template.** The first template is `react`, a LangGraph `StateGraph` with two
  nodes (`reason`, `act`) and conditional edges. `reason` asks the model for the next step;
  `act` runs the pending tool. Both nodes receive `spec`, a `reasoner`, a `tool_runner`, an
  `emit` and the loop threshold through the graph's `config["configurable"]`, so the graph
  itself is stateless and reusable across runs and tenants.
- **Action protocol.** The model is instructed to reply with a single JSON object, either
  `{"action": "tool", "tool": <name>, "args": {...}, "thought": ...}` or
  `{"action": "final", "content": ...}`. `parse_action` extracts the first balanced JSON
  object and **degrades gracefully**: anything that is not a well-formed tool directive is
  treated as the final answer, so a model that ignores the protocol still answers instead
  of failing the run. Tool observations are fed back as `user` messages prefixed with
  `Observation:` so the loop works without a `tool` role.
- **Safety valves (in the graph).** The same tool with identical arguments
  `loop_threshold` times raises `loop_detected`; reaching `max_turns` raises
  `max_turns_exceeded`. A timeout bounds the whole run. All three terminate the graph with
  a readable error event rather than looping forever.
- **Tool allow-list.** `act` checks the resolved `AgentSpec.tools` before calling the
  gateway; a tool outside the allow-list yields a `blocked` tool result with error
  `tool_not_allowed` and never reaches the gateway.
- **SSE contract.** The executor streams exactly six event kinds — `token`, `thought`,
  `tool_call`, `tool_result`, `done`, `error` — and always ends with `done`, which carries
  the terminal `RunResult` (status, final text, turns, tokens, cost, artifact hash, trace
  id, engine).
- **Two engines, one contract.** The default engine runs the graph in-process
  (`AgentExecutor`). When `temporal.enabled` is set, the same turn is executed as a
  Temporal workflow (`AgentRunWorkflow`) whose activities are the graph nodes; the API
  subscribes to the run's Redis channel before starting the workflow and relays the same
  SSE frames, so a run continues after the client disconnects and can be resumed by
  `session_id`.
- **Persistence.** The transcript (`user` + final `assistant` message) is written to
  `messages` with explicit microsecond timestamps, so ordering is stable on every backend.

## Rationale

- A single JSON action contract is provider-independent and keeps the zero-cost local path
  viable, while still going through the gateway for alias resolution, metering and quota.
- Injecting the reasoner/tool-runner as callables (rather than importing the gateways
  inside the graph) keeps the graph pure and trivially testable with scripted fakes.
- Making the safety valves part of the graph — and re-implementing them in the workflow —
  means they hold regardless of which engine runs the turn.

## Consequences

- Adding a template (`rag_chat`, `plan_execute`) is a new module plus a registry entry;
  adding a second engine does not change the SSE contract or the API.
- The JSON protocol costs some prompt tokens versus native function-calling; acceptable
  because it is what makes the platform provider-agnostic.
- The durable engine requires a Temporal server and Redis to exercise; the in-process
  engine is the default and the fully-tested path.
