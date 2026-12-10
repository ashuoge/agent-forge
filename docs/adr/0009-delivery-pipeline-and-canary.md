# ADR 0009 — Delivery pipeline, immutable promotion and canary analysis

- **Status**: Accepted
- **Date**: 2026-12-06
- **Context**: M11 requires one image to move through environments, digest-pinned GitOps
  promotion, migration safety, supply-chain evidence and automated canary decisions.

## Decision

1. **Helm is the single packaging unit.** `deploy/helm/agentforge` renders the backend, the
   console, the pre-install migration Job and all policy objects. `values-local.yaml`,
   `values-staging.yaml` and `values-prod.yaml` differ only in configuration, replicas and
   infrastructure endpoints; the image identity is a digest in staging/prod. ArgoCD
   Applications for both environments point at the same chart path.

2. **One frontend image, same-origin API.** The browser calls relative `/api` and `/readyz`
   URLs. In development Vite proxies them; in every deployed environment the console's
   nginx renders `${BACKEND_URL}` at container start and proxies the same paths. This
   removes `VITE_API_BASE_URL` bake-in and makes the frontend image portable.

3. **Migrations run as a pre-install/pre-upgrade hook** using the backend image itself. The
   `scripts/check_migrations.py` gate blocks destructive DDL (`drop`, `rename`, type or
   nullability changes) and rejects multi-head revision graphs. Breaking changes must use
   expand/contract across two releases.

4. **Immutable promotion.** `release.yml` builds backend and frontend, scans with Trivy,
   emits SPDX SBOMs, signs with cosign keyless and opens a GitOps PR that pins the resulting
   digests in `values-staging.yaml`. Production promotion is a separate reviewed change, so a
   rollback is a digest revert.

5. **Canary analysis is automated.** `deploy/argo/rollout.yaml` advances 5% → 25% → 100%
   with `AnalysisTemplate` checks on error rate (<2%), p95 latency (<2.5s) and cost per
   request (<$0.05). A failing analysis aborts the rollout; because behaviour versions are
   separate slots, behaviour rollback stays a sub-30-second, no-restart operation.

6. **Runtime artifacts ship with the image.** `Dockerfile.backend` copies `config/`,
   `prompts/`, `policies/`, `agents/` and `evals/`, and `AGENTFORGE_REPO_ROOT=/app` makes
   prompt hashes and Rego policies resolvable in-cluster. `var/` and `prompts/generated/` are
   writable emptyDirs because ingestion and the scaffolding endpoint write there; generated
   drafts must be committed or moved to artifact storage before they can be promoted.

## Consequences

- The same backend and frontend images are reproducible across environments; only values
  change. A rollback never involves a rebuild.
- NetworkPolicy defaults to deny; the chart explicitly allows ingress from the ingress
  controller, backend egress to in-namespace datastores and (optionally) external model APIs.
- If a deployment uses the Helm `Deployment` rather than the Argo `Rollout`, canary
  progression is not automatic; those clusters must enable the Rollouts manifest and the
  Prometheus analysis endpoint.
- The scaffolding endpoint writes generated prompts to ephemeral storage in Kubernetes. It
  is a drafting aid, not a durable artifact store; promoting a generated agent requires
  committing its prompt and manifest.