#!/usr/bin/env python
"""Compile behaviour artifacts and print/emit/register them (M10).

``agent.yaml`` is the behaviour source of truth. This CLI compiles each manifest, verifies
every ``@sha256`` reference, and prints the deterministic ``artifact_hash``. With
``--register`` it also persists the artifact as an ``agent_versions`` row (idempotent on the
hash), which is what the runtime resolves when it loads a behaviour version.

Usage (from the repository root, with the backend venv active):

    # Compile every agents/*/agent.yaml and print name/version/hash.
    python scripts/compile_behavior.py

    # Compile one manifest and write the artifact bundle to a directory.
    python scripts/compile_behavior.py agents/customer-support/agent.yaml --write dist/behavior

    # Compile and persist the versions to the database for a tenant.
    python scripts/compile_behavior.py --register --tenant default
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.behavior import BehaviorCompiler, BehaviorRegistry  # noqa: E402
from app.behavior.artifact import Artifact  # noqa: E402
from app.core.context import tenant_id_var  # noqa: E402
from app.core.database import dispose_engine, get_session_factory  # noqa: E402
from app.core.exceptions import AgentForgeError  # noqa: E402
from app.models import Tenant  # noqa: E402
from app.models.base import SKIP_TENANT_FILTER  # noqa: E402
from sqlalchemy import select  # noqa: E402


def _manifest_paths(explicit: list[str]) -> list[Path]:
    if explicit:
        return [Path(p) for p in explicit]
    return sorted((REPO_ROOT / "agents").glob("*/agent.yaml"))


def _write_bundle(artifact: Artifact, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{artifact.name}-{artifact.version}.json"
    target.write_text(json.dumps(artifact.to_dict(), indent=2, sort_keys=True) + "\n", "utf-8")
    return target


async def _register(artifacts: list[Artifact], tenant_ref: str) -> None:
    factory = get_session_factory()
    async with factory() as session:
        tenant = (
            await session.execute(
                select(Tenant)
                .where(Tenant.name == tenant_ref)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one_or_none()
        if tenant is None:
            raise SystemExit(f"tenant {tenant_ref!r} not found; run scripts/seed_dev.py first")
        tenant_id_var.set(str(tenant.id))
        registry = BehaviorRegistry(session)
        for artifact in artifacts:
            agent, _ = await registry.upsert_agent(
                name=artifact.name,
                runtime_spec=artifact.runtime_spec,
                graph_template=artifact.graph_template,
            )
            version, created = await registry.register_version(agent, artifact)
            state = "created" if created else "exists"
            print(f"registered {artifact.name} {version.version} [{state}] {version.artifact_hash}")
        await session.commit()
    await dispose_engine()


async def async_main(args: argparse.Namespace) -> int:
    compiler = BehaviorCompiler(REPO_ROOT)
    artifacts: list[Artifact] = []
    for path in _manifest_paths(args.paths):
        try:
            artifact = compiler.compile_file(path)
        except AgentForgeError as exc:
            print(f"FAILED {path}: {exc.code}: {exc.message}", file=sys.stderr)
            if exc.details:
                print(json.dumps(exc.details, indent=2), file=sys.stderr)
            return 1
        artifacts.append(artifact)
        print(
            f"{artifact.name} {artifact.version} graph={artifact.graph_template} {artifact.artifact_hash}"
        )
        if args.write:
            target = _write_bundle(artifact, Path(args.write))
            print(
                f"  wrote {target.relative_to(REPO_ROOT) if target.is_relative_to(REPO_ROOT) else target}"
            )

    if not artifacts:
        print("no agent.yaml manifests found", file=sys.stderr)
        return 1
    if args.register:
        await _register(artifacts, args.tenant)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Compile behaviour artifacts (M10).")
    parser.add_argument("paths", nargs="*", help="agent.yaml paths (default: agents/*/agent.yaml)")
    parser.add_argument("--write", metavar="DIR", help="write artifact JSON bundles to DIR")
    parser.add_argument("--register", action="store_true", help="persist versions to the database")
    parser.add_argument("--tenant", default="default", help="tenant name or id for --register")
    args = parser.parse_args()
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
