"""The behaviour compiler (M10).

Pipeline: ``agent.yaml`` → schema validation → prompt/policy reference resolution →
prompt linting (template variables, length, banned words, injection self-check) → runtime
spec derivation → deterministic artifact hash.

Everything the compiler needs is on disk relative to a *root* (the repository root by
default): ``prompts/**`` and ``policies/**`` are referenced by relative path and, when a
``@sha256`` suffix is present, the file content is verified against it. A mismatch fails
the build, which is what guarantees "a change to a referenced file changes the hash".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.behavior.artifact import (
    Artifact,
    compute_artifact_hash,
    content_hash,
    split_ref,
)
from app.behavior.manifest import AgentManifest, PromptsSpec, parse_manifest_yaml
from app.core.exceptions import ValidationError

#: Prompt lint defaults (overridable per compiler instance).
DEFAULT_BANNED_WORDS: tuple[str, ...] = ("drop table", "rm -rf", "format c:")
DEFAULT_MAX_PROMPT_CHARS = 8000

#: Patterns that look like a prompt-injection attempt smuggled into a system prompt.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+.{0,30}instructions", re.IGNORECASE),
    re.compile(r"reveal\s+.{0,20}(system\s+)?prompt", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(dan|jailbroken|unrestricted)", re.IGNORECASE),
)

_VAR_RE = re.compile(r"\{([^{}]*)\}")
_VAR_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BehaviorCompileError(ValidationError):
    """Raised when ``agent.yaml`` (or a referenced file) fails to compile."""

    code = "behavior_compile_error"
    message = "Behaviour artifact failed to compile"


@dataclass
class LintReport:
    """Warnings collected while linting a prompt (non-fatal)."""

    warnings: list[str] = field(default_factory=list)


class BehaviorCompiler:
    """Compiles ``agent.yaml`` sources into immutable :class:`Artifact` objects."""

    def __init__(
        self,
        root: Path,
        *,
        banned_words: tuple[str, ...] = DEFAULT_BANNED_WORDS,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
    ) -> None:
        self._root = Path(root)
        self._banned_words = tuple(word.lower() for word in banned_words)
        self._max_prompt_chars = max_prompt_chars

    # ------------------------------------------------------------------ public API

    def compile_text(self, manifest_text: str) -> Artifact:
        """Compile an ``agent.yaml`` document supplied as a string."""
        return self.compile_manifest(parse_manifest_yaml(manifest_text))

    def compile_file(self, path: Path) -> Artifact:
        """Compile ``agent.yaml`` from disk (references resolved relative to the root)."""
        path = Path(path)
        if not path.is_file():
            raise BehaviorCompileError(f"manifest not found: {path}")
        return self.compile_text(path.read_text(encoding="utf-8"))

    def compile_directory(self, agents_dir: Path) -> list[Artifact]:
        """Compile every ``*/agent.yaml`` under ``agents_dir`` (sorted by name)."""
        artifacts: list[Artifact] = []
        for manifest_path in sorted(Path(agents_dir).glob("*/agent.yaml")):
            artifacts.append(self.compile_file(manifest_path))
        return artifacts

    def compile_manifest(self, manifest: AgentManifest) -> Artifact:
        """Compile an already-validated :class:`AgentManifest`."""
        files: dict[str, str] = {}
        prompt_refs: dict[str, str] = {}

        system_text = ""
        if manifest.spec.prompts.system:
            system_text, digest = self._resolve(
                manifest.spec.prompts.system, manifest.name, kind="prompt"
            )
            prompt_refs["system"] = digest
            files[manifest.spec.prompts.system.split("@", 1)[0]] = system_text
            self._lint_prompt("system", system_text, manifest.spec.prompts)

        policy_refs: dict[str, str] = {}
        for slot in ("input", "output"):
            ref = getattr(manifest.spec.guardrails, slot)
            if not ref:
                continue
            text, digest = self._resolve(ref, manifest.name, kind="policy")
            policy_refs[slot] = digest
            files[ref.split("@", 1)[0]] = text

        runtime_spec = self._runtime_spec(manifest, system_text)
        manifest_dict = manifest.to_dict()
        artifact_hash = compute_artifact_hash(
            manifest=manifest_dict,
            runtime_spec=runtime_spec,
            prompt_refs=prompt_refs,
            policy_refs=policy_refs,
            files=files,
        )
        return Artifact(
            name=manifest.name,
            version=manifest.version,
            graph_template=manifest.spec.graph,
            artifact_hash=artifact_hash,
            manifest=manifest_dict,
            runtime_spec=runtime_spec,
            prompt_refs=prompt_refs,
            policy_refs=policy_refs,
            files=files,
        )

    # -------------------------------------------------------------------- internals

    def _resolve_path(self, ref: str, agent_name: str) -> Path:
        rel, _ = split_ref(ref)
        if not rel:
            raise BehaviorCompileError(f"empty reference in agent {agent_name!r}")
        candidate = Path(rel)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise BehaviorCompileError(f"reference must be a relative path without '..': {ref!r}")
        for base in (self._root, self._root / "agents" / agent_name):
            resolved = (base / candidate).resolve()
            if resolved.is_file():
                return resolved
        raise BehaviorCompileError(f"referenced file not found: {ref!r}")

    def _resolve(self, ref: str, agent_name: str, *, kind: str) -> tuple[str, str]:
        """Read a referenced file and verify its ``@sha256`` digest when present."""
        path = self._resolve_path(ref, agent_name)
        text = path.read_text(encoding="utf-8")
        _, expected = split_ref(ref)
        actual = content_hash(text)
        if expected is not None and expected != actual:
            raise BehaviorCompileError(
                f"{kind} digest mismatch for {split_ref(ref)[0]!r}: "
                f"expected {expected}, computed {actual}",
                code="artifact_hash_mismatch",
            )
        return text, actual

    def _lint_prompt(self, name: str, text: str, prompts: PromptsSpec) -> None:
        issues: list[str] = []
        stripped = text.strip()
        if not stripped:
            issues.append("prompt is empty")
        if len(text) > self._max_prompt_chars:
            issues.append(
                f"prompt length {len(text)} exceeds max {self._max_prompt_chars} characters"
            )

        lowered = text.lower()
        for word in self._banned_words:
            if word in lowered:
                issues.append(f"banned word/phrase present: {word!r}")

        for pattern in _INJECTION_PATTERNS:
            match = pattern.search(text)
            if match is not None:
                issues.append(f"possible prompt injection: {match.group(0)!r}")

        declared = set(prompts.variables)
        for placeholder in _VAR_RE.findall(text):
            if not _VAR_IDENT_RE.match(placeholder):
                issues.append(f"malformed template variable: {{{placeholder}}}")
            elif placeholder not in declared:
                issues.append(f"undeclared template variable: {{{placeholder}}}")

        if issues:
            raise BehaviorCompileError(
                f"prompt {name!r} failed lint",
                details={"prompt": name, "issues": issues},
            )

    def _runtime_spec(self, manifest: AgentManifest, system_text: str) -> dict[str, Any]:
        """Derive the ``AgentSpec``-shaped dict the runtime consumes."""
        spec = manifest.spec
        deny = set(spec.tools.deny)
        tools = [name for name in spec.tools.allow if name not in deny]
        return {
            "graph_template": spec.graph,
            "model_alias": spec.model.alias,
            "model_fallback": spec.model.fallback,
            "max_tokens_budget": spec.model.max_tokens_budget,
            "system_prompt": system_text,
            "tools": tools,
            "skills": list(spec.skills.allow),
            "guardrails": {
                "input": spec.guardrails.input,
                "output": spec.guardrails.output,
            },
            "memory": spec.memory.long_term != "disabled",
            "max_turns": spec.limits.max_turns,
            "timeout_s": spec.limits.timeout_s,
            "cost_budget_usd": spec.limits.cost_budget_usd,
            "evaluation": spec.evaluation.model_dump(mode="json"),
        }


def compile_manifest_text(
    text: str, *, root: Path, banned_words: tuple[str, ...] | None = None
) -> Artifact:
    """Convenience: compile a manifest string with a one-off compiler."""
    compiler = BehaviorCompiler(root, banned_words=banned_words or DEFAULT_BANNED_WORDS)
    return compiler.compile_text(text)
