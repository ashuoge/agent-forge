"""M10 behaviour artifacts: the agent.yaml source of truth, its compiler, hash, registry,
traffic slots and structured diff."""

from __future__ import annotations

from app.behavior.artifact import Artifact, compute_artifact_hash, content_hash, split_ref
from app.behavior.compiler import (
    BehaviorCompileError,
    BehaviorCompiler,
    compile_manifest_text,
)
from app.behavior.diff import diff_manifests, diff_values, diff_versions
from app.behavior.manifest import AgentManifest, parse_manifest, parse_manifest_yaml
from app.behavior.registry import BehaviorRegistry
from app.behavior.slots import SlotService

__all__ = [
    "AgentManifest",
    "Artifact",
    "BehaviorCompileError",
    "BehaviorCompiler",
    "BehaviorRegistry",
    "SlotService",
    "compile_manifest_text",
    "compute_artifact_hash",
    "content_hash",
    "diff_manifests",
    "diff_values",
    "diff_versions",
    "parse_manifest",
    "parse_manifest_yaml",
    "split_ref",
]
