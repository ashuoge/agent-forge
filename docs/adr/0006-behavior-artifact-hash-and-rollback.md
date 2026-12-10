# ADR 0006 — Behaviour-artifact hashing, idempotent versions and slot rollback

- **Status**: Accepted
- **Context**: ADR 0002 established that behaviour is a first-class artifact. Step 7 (M10)
  had to pin down the exact mechanics: what goes into the hash, how a re-compile avoids
  creating duplicate versions, and how rollback achieves "≤30s, no restart".

## Decision

**Hash inputs are canonical and complete.** `artifact_hash = sha256(canonical_json(...))`
over `{manifest, runtime_spec, prompt_refs, policy_refs, files}` where `files` maps every
resolved prompt/policy path to its content. Consequences:

- YAML key order never changes the hash (canonical JSON sorts keys).
- Editing a referenced `prompts/*.md` or `policies/*.rego` changes the hash *even if
  `agent.yaml` is untouched* — the digest is what the runtime identity is built on.
- A `path@sha256:...` reference is verified at compile time; a stale digest fails the build
  (`artifact_hash_mismatch`) rather than silently drifting.

**Version registration is idempotent on the hash.** `register_version` looks up
`(agent_id, artifact_hash)` first and returns the existing row when found. Recompiling
unchanged sources is a no-op that returns the same version, so the registry never
accumulates duplicate rows for identical behaviour.

**Lineage is explicit.** A new version records `parent_hash` = the agent's current
production version, so the diff/promotion path always has a baseline.

**Rollback is a slot rewrite, not a deploy.** `behavior_slots` binds `traffic_pct` per
`(agent, env)`. Rollback promotes the target version and rewrites its environment's slots
to `{target: 100}`. The runtime resolves the version per new request from the slots
(`SlotService.select_version`, weighted by traffic) and pins it on the session, so the next
request hits the old hash with no process restart.

**Promotion demotes siblings.** Exactly one version per agent is `production`; promoting
another moves the previous production version to `deprecated`, and the `agents` row's spec
is refreshed to the promoted version for the fast path.

**Diff is structured, not textual.** `diff_versions` compares the spec leaf-by-leaf and
prompts/policies by digest, so a reviewer sees *what* changed (tool added, `max_turns`
4→8, system prompt digest changed) rather than a blob diff.

## Rationale

- Deterministic hashes make the P2 behaviour pipeline cacheable and the eval gate
  meaningful: identical behaviour ⇒ identical hash ⇒ reuse previous eval results.
- Idempotent registration makes the compile step safe to run on every PR and every boot.
- Slots decouple canary/rollback from deployment, satisfying the ≤30s rollback DoD.

## Consequences

- The compiler must resolve every reference it hashes; unreferenced files are irrelevant.
- Slot traffic per environment is validated to sum to ≤100%; leftover traffic falls back to
  the production version.
- The runtime records `artifact_hash` on every message and returns `X-Artifact-Hash`, so
  traces, transcripts and responses all point at the same behaviour identity.
