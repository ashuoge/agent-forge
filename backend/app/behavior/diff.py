"""Structured diff between two behaviour versions (M10).

Answers "what behaviourally changed between version A and version B?" without reading
diffs of opaque blobs: the spec (model, tools, guardrails, limits, memory, evaluation) is
compared leaf-by-leaf and prompt/policy changes are compared by their ``@sha256`` digest.
"""

from __future__ import annotations

from typing import Any

from app.models import AgentVersion

_MISSING = object()


def _flatten(data: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested mappings into ``a.b.c`` → leaf-value pairs (lists kept whole)."""
    out: dict[str, Any] = {}
    if not isinstance(data, dict):
        return {prefix: data} if prefix else {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(_flatten(value, path))
        else:
            out[path] = value
    return out


def diff_values(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """Leaf-level diff producing ``{path, op, old, new}`` records (``op`` ∈ added/removed/changed)."""
    changes: list[dict[str, Any]] = []
    for path in sorted(set(old) | set(new)):
        before = old.get(path, _MISSING)
        after = new.get(path, _MISSING)
        if before == after:
            continue
        if before is _MISSING:
            op = "added"
        elif after is _MISSING:
            op = "removed"
        else:
            op = "changed"
        changes.append(
            {
                "path": path,
                "op": op,
                "old": None if before is _MISSING else before,
                "new": None if after is _MISSING else after,
            }
        )
    return changes


def _group(changes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    sections: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        section = change["path"].split(".")[0]
        sections.setdefault(section, []).append(change)
    return sections


def diff_manifests(old_manifest: dict[str, Any], new_manifest: dict[str, Any]) -> dict[str, Any]:
    """Compare two raw ``agent.yaml`` documents."""
    changes = diff_values(_flatten(old_manifest), _flatten(new_manifest))
    return {"changed": bool(changes), "changes": changes, "sections": _group(changes)}


def diff_versions(old: AgentVersion, new: AgentVersion) -> dict[str, Any]:
    """Compare two persisted versions: spec (minus the inline prompt) and prompt digests."""
    old_spec = {k: v for k, v in (old.spec_json or {}).items() if k != "system_prompt"}
    new_spec = {k: v for k, v in (new.spec_json or {}).items() if k != "system_prompt"}
    spec_changes = diff_values(_flatten(old_spec), _flatten(new_spec))

    prompt_changes = diff_values(
        _flatten(old.prompt_refs_json or {}), _flatten(new.prompt_refs_json or {})
    )
    sections = _group(spec_changes)
    if prompt_changes:
        sections["prompts"] = prompt_changes

    tools = {
        "added": [
            name
            for name in (new_spec.get("tools") or [])
            if name not in (old_spec.get("tools") or [])
        ],
        "removed": [
            name
            for name in (old_spec.get("tools") or [])
            if name not in (new_spec.get("tools") or [])
        ],
    }

    return {
        "from_hash": old.artifact_hash,
        "to_hash": new.artifact_hash,
        "from_version": old.version,
        "to_version": new.version,
        "changed": bool(spec_changes or prompt_changes),
        "changes": spec_changes,
        "prompts": prompt_changes,
        "tools": tools,
        "sections": sections,
    }
