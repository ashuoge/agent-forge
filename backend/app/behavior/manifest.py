"""Schema for the ``agent.yaml`` behaviour source (M10).

``agent.yaml`` is the *source of truth* for an agent's behaviour: which graph template it
runs, which model alias it resolves through the gateway, which prompts and guardrail
policies it references (by ``@sha256`` digest), which tools it may call and the limits,
memory and evaluation policy it is bound to.

Only the schema lives here; compiling, hashing and versioning are handled by
:mod:`app.behavior.compiler`, :mod:`app.behavior.artifact` and
:mod:`app.behavior.registry`.
"""

from __future__ import annotations

from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import ValidationError

#: Graph templates a manifest may declare. ``react`` is implemented today; ``rag_chat``
#: and ``plan_execute`` land with M4/M5 and are accepted here so their artifacts can be
#: authored and versioned ahead of the runtime.
GRAPH_TEMPLATES = ("react", "rag_chat", "plan_execute")

API_VERSION = "agentforge/v1"
KIND = "Agent"


class _Strict(BaseModel):
    """Reject unknown keys so a typo in ``agent.yaml`` fails the build, not silently."""

    model_config = ConfigDict(extra="forbid")


class ModelSpec(_Strict):
    alias: str = Field(min_length=1)
    fallback: str | None = None
    max_tokens_budget: int | None = Field(default=None, gt=0)


class PromptsSpec(_Strict):
    system: str = ""
    #: Template variables the system prompt is allowed to interpolate. Any ``{var}``
    #: placeholder not listed here fails compilation.
    variables: list[str] = Field(default_factory=list)


class ToolsSpec(_Strict):
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class SkillsSpec(_Strict):
    #: Skill names resolved through ``skills/<name>.yaml`` at request time (hot reload).
    allow: list[str] = Field(default_factory=list)


class GuardrailsSpec(_Strict):
    input: str | None = None
    output: str | None = None


class MemorySpec(_Strict):
    short_term: str | None = None
    long_term: str | None = None


class LimitsSpec(_Strict):
    max_turns: int = Field(default=8, ge=1, le=50)
    timeout_s: float = Field(default=60.0, gt=0)
    cost_budget_usd: float | None = Field(default=None, gt=0)


class GatesSpec(_Strict):
    regression: dict[str, float] = Field(default_factory=dict)
    absolute: dict[str, float] = Field(default_factory=dict)
    cost: dict[str, float] = Field(default_factory=dict)


class EvaluationSpec(_Strict):
    suite: str | None = None
    gates: GatesSpec = Field(default_factory=GatesSpec)


class SpecBody(_Strict):
    graph: str = "react"
    model: ModelSpec
    prompts: PromptsSpec = Field(default_factory=PromptsSpec)
    tools: ToolsSpec = Field(default_factory=ToolsSpec)
    skills: SkillsSpec = Field(default_factory=SkillsSpec)
    guardrails: GuardrailsSpec = Field(default_factory=GuardrailsSpec)
    memory: MemorySpec = Field(default_factory=MemorySpec)
    limits: LimitsSpec = Field(default_factory=LimitsSpec)
    evaluation: EvaluationSpec = Field(default_factory=EvaluationSpec)

    @field_validator("graph")
    @classmethod
    def _known_graph(cls, value: str) -> str:
        if value not in GRAPH_TEMPLATES:
            raise ValueError(f"graph must be one of {sorted(GRAPH_TEMPLATES)}")
        return value


class MetadataSpec(_Strict):
    name: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=40)


class AgentManifest(_Strict):
    """Validated in-memory representation of one ``agent.yaml`` document."""

    apiVersion: str = API_VERSION
    kind: str = KIND
    metadata: MetadataSpec
    spec: SpecBody

    @field_validator("apiVersion")
    @classmethod
    def _api_version(cls, value: str) -> str:
        if value != API_VERSION:
            raise ValueError(f"apiVersion must be {API_VERSION!r}")
        return value

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if value != KIND:
            raise ValueError(f"kind must be {KIND!r}")
        return value

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def version(self) -> str:
        return self.metadata.version

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def parse_manifest(data: dict[str, Any]) -> AgentManifest:
    """Validate a decoded YAML mapping into an :class:`AgentManifest`."""
    try:
        return AgentManifest.model_validate(data)
    except PydanticValidationError as exc:
        raise ValidationError(
            "agent.yaml failed schema validation",
            code="manifest_schema_error",
            details=exc.errors(include_url=False, include_input=False),
        ) from exc


def parse_manifest_yaml(text: str) -> AgentManifest:
    """Parse and validate a raw ``agent.yaml`` string."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValidationError("agent.yaml is not valid YAML", code="manifest_yaml_error") from exc
    if not isinstance(data, dict):
        raise ValidationError(
            "agent.yaml must contain a mapping at the top level", code="manifest_yaml_error"
        )
    return parse_manifest(data)
