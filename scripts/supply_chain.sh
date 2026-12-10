#!/usr/bin/env bash
# Supply-chain scan: secrets, Python deps, npm deps, application code, image + SBOM.
#
# Local usage:
#   ./scripts/supply_chain.sh
#   ./scripts/supply_chain.sh --image ghcr.io/org/repo-backend@sha256:...
#   STRICT=1 ./scripts/supply_chain.sh     # fail when a scanner is missing
#
# In CI every scanner is installed, so STRICT=1 is used by the release workflow.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

STRICT="${STRICT:-0}"
IMAGE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --image)
      IMAGE="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,14p' "$0"
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

have() { command -v "$1" >/dev/null 2>&1; }

skip() {
  echo "==> [skip] $1 is not installed"
  if [[ "$STRICT" == "1" ]]; then
    exit 1
  fi
}

echo "==> migration compatibility"
python scripts/check_migrations.py

if have gitleaks; then
  echo "==> gitleaks"
  gitleaks detect --source . --no-git --redact --verbose
else
  skip gitleaks
fi

if have bandit; then
  echo "==> bandit"
  bandit -q -r backend/app -x backend/tests
else
  skip bandit
fi

if have pip-audit; then
  echo "==> pip-audit"
  pip-audit --local --progress-spinner off
else
  skip pip-audit
fi

if have npm; then
  echo "==> npm audit"
  npm audit --prefix frontend --audit-level=high
else
  skip npm
fi

if have trivy; then
  echo "==> trivy filesystem"
  trivy fs --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --exit-code 1 \
    --skip-dirs backend/.venv --skip-dirs frontend/node_modules --skip-dirs frontend/dist .
else
  skip trivy
fi

if [[ -n "$IMAGE" ]]; then
  mkdir -p dist
  if have syft; then
    echo "==> syft SBOM"
    syft "$IMAGE" -o spdx-json="dist/sbom-$(echo "$IMAGE" | tr '/:@' '___').spdx.json"
  else
    skip syft
  fi
  if have cosign; then
    echo "==> cosign verify"
    cosign verify "$IMAGE" \
      --certificate-identity-regexp "https://github.com/.*" \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com
  else
    skip cosign
  fi
  if have trivy; then
    echo "==> trivy image"
    trivy image --severity HIGH,CRITICAL --exit-code 1 "$IMAGE"
  fi
fi

echo "supply-chain scan complete"