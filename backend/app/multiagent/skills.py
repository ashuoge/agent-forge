"""Skill registry (M5).

A *skill* bundles a tool allow-list, a prompt fragment, examples and a version. Skills are
plain YAML files under ``skills/`` so they can be reviewed like behaviour artifacts. The
registry keys its cache by file mtime: replacing a skill file with a new version is picked
up by the next request without restarting anything, while in-flight sessions keep the
result they already produced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import get_logger

logger = get_logger("multiagent.skills")

API_VERSION = "agentforge/v1"


@dataclass(frozen=True)
class Skill:
    name: str
    version: str
    description: str = ""
    tools: list[str] = field(default_factory=list)
    prompt_fragment: str = ""
    examples: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "tools": list(self.tools),
            "prompt_fragment": self.prompt_fragment,
            "examples": list(self.examples),
        }

    def to_card(self) -> dict[str, Any]:
        return {
            "id": self.name,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "tags": list(self.tools),
        }


class SkillRegistry:
    """Load, validate and hot-reload skill YAML files."""

    def __init__(self, root: Path | None = None) -> None:
        settings = get_settings()
        self._root = root or (settings.repo_root / "skills")
        self._cache: dict[str, tuple[float, Skill]] = {}

    @property
    def root(self) -> Path:
        return self._root

    def list(self) -> list[Skill]:
        if not self._root.is_dir():
            return []
        skills: list[Skill] = []
        for path in sorted(self._root.glob("*.yaml")):
            try:
                skills.append(self._load(path))
            except ValidationError as exc:
                logger.warning(
                    "skipping invalid skill", extra={"path": str(path), "error": exc.message}
                )
        return skills

    def get(self, name: str) -> Skill:
        path = self._root / f"{name}.yaml"
        if not path.is_file():
            raise NotFoundError(f"skill {name!r} not found", code="skill_not_found")
        return self._load(path)

    def resolve(self, names: list[str]) -> list[Skill]:
        skills: list[Skill] = []
        for name in names:
            try:
                skills.append(self.get(name))
            except NotFoundError:
                logger.warning("agent references an unknown skill", extra={"skill": name})
        return skills

    def _load(self, path: Path) -> Skill:
        mtime = path.stat().st_mtime
        cached = self._cache.get(path.stem)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        skill = _parse_skill(data, path)
        self._cache[path.stem] = (mtime, skill)
        return skill


def _parse_skill(data: dict[str, Any], path: Path) -> Skill:
    if not isinstance(data, dict):
        raise ValidationError(f"skill {path.name} must be a mapping", code="skill_invalid")
    if data.get("apiVersion") != API_VERSION or data.get("kind") != "Skill":
        raise ValidationError(
            f"skill {path.name} must declare apiVersion={API_VERSION!r} and kind='Skill'",
            code="skill_invalid",
        )
    metadata = data.get("metadata") or {}
    spec = data.get("spec") or {}
    name = str(metadata.get("name") or path.stem)
    version = str(metadata.get("version") or "")
    if not version:
        raise ValidationError(f"skill {name!r} is missing metadata.version", code="skill_invalid")
    tools = spec.get("tools") or []
    if not isinstance(tools, list):
        raise ValidationError(f"skill {name!r} tools must be a list", code="skill_invalid")
    examples = spec.get("examples") or []
    if not isinstance(examples, list):
        raise ValidationError(f"skill {name!r} examples must be a list", code="skill_invalid")
    return Skill(
        name=name,
        version=version,
        description=str(metadata.get("description") or ""),
        tools=[str(tool) for tool in tools],
        prompt_fragment=str(spec.get("prompt_fragment") or ""),
        examples=[item for item in examples if isinstance(item, dict)],
    )


def registry() -> SkillRegistry:
    return SkillRegistry()
