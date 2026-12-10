"""Deterministic behaviour-artifact identity (M10).

The *artifact hash* is the identity of a behaviour version. It is derived from the
canonical manifest plus the exact bytes of every referenced prompt and policy file, so:

* compiling the same sources twice yields the same hash (no false ``changed``);
* changing any referenced file, prompt reference or spec field yields a new hash;
* the hash is stable across machines (canonical JSON, sorted keys, UTF-8).

The runtime loads a version *by hash*, and traces/messages record it, which is how any
answer can be traced back to the behaviour version that produced it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

HASH_PREFIX = "sha256:"

_REF_RE = re.compile(r"^(?P<path>.+?)@sha256:(?P<digest>[0-9a-fA-F]{8,64})$")


def sha256_hex(text: str) -> str:
    """Hex sha256 of ``text`` encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(text: str) -> str:
    """``sha256:<hex>`` digest of a file's contents."""
    return HASH_PREFIX + sha256_hex(text)


def split_ref(ref: str) -> tuple[str, str | None]:
    """Split ``path@sha256:abc`` into ``(path, 'sha256:abc')``; plain paths keep ``None``."""
    match = _REF_RE.match(ref.strip())
    if match is None:
        return ref.strip(), None
    return match.group("path").strip(), HASH_PREFIX + match.group("digest").lower()


def canonical_json(data: Any) -> str:
    """Deterministic JSON serialisation used as hashing input."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class Artifact:
    """A compiled, immutable behaviour artifact."""

    name: str
    version: str
    graph_template: str
    artifact_hash: str
    manifest: dict[str, Any]
    runtime_spec: dict[str, Any]
    prompt_refs: dict[str, str] = field(default_factory=dict)
    policy_refs: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "graph_template": self.graph_template,
            "artifact_hash": self.artifact_hash,
            "manifest": self.manifest,
            "runtime_spec": self.runtime_spec,
            "prompt_refs": self.prompt_refs,
            "policy_refs": self.policy_refs,
            "files": self.files,
        }


def compute_artifact_hash(
    *,
    manifest: dict[str, Any],
    prompt_refs: dict[str, str],
    policy_refs: dict[str, str],
    files: dict[str, str],
    runtime_spec: dict[str, Any],
) -> str:
    """Deterministically hash a resolved artifact.

    ``files`` maps each resolved source path to its content, which is what makes a change
    to a *referenced* file (even without touching ``agent.yaml``) alter the hash.
    """
    payload = {
        "manifest": manifest,
        "runtime_spec": runtime_spec,
        "prompt_refs": prompt_refs,
        "policy_refs": policy_refs,
        "files": files,
    }
    return HASH_PREFIX + sha256_hex(canonical_json(payload))
