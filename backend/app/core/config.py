"""Layered application configuration.

Priority (highest first):
  1. explicit init kwargs (used mainly by tests)
  2. environment variables (prefix ``AGENTFORGE_``)
  3. ``.env`` file
  4. ``config/base.yaml`` deep-merged with ``config/{env}.yaml``
  5. file secrets

Environment selection is driven by the ``AGENTFORGE_ENV`` variable (default ``local``).
A deterministic ``config_digest`` is exposed so the running process can prove which
configuration it booted with.
"""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)


def _detect_repo_root() -> Path:
    """Locate the repository root in both source checkouts and the container image.

    In a source checkout ``app/core/config.py`` sits under ``backend/``; in the image the
    package lives at ``/app/app`` with prompts/policies/config copied next to it. The
    explicit ``AGENTFORGE_REPO_ROOT`` override wins, which is what the image sets.
    """
    override = os.getenv("AGENTFORGE_REPO_ROOT")
    if override:
        return Path(override).resolve()
    source_root = Path(__file__).resolve().parents[3]
    if (source_root / "config").is_dir() or (source_root / "backend" / "app").is_dir():
        return source_root
    return Path(__file__).resolve().parents[2]


REPO_ROOT = _detect_repo_root()
CONFIG_DIR = REPO_ROOT / "config"

VALID_ENVS = {"local", "staging", "prod"}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``override`` into ``base`` without mutating inputs."""
    out = dict(base)
    for key, value in override.items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_yaml_config(env: str) -> dict[str, Any]:
    """Deep-merge ``base.yaml`` with ``{env}.yaml`` into a flat-ish nested dict."""
    merged: dict[str, Any] = {}
    for name in ("base.yaml", f"{env}.yaml"):
        path = CONFIG_DIR / name
        if path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                raise ValueError(f"config file {path} must contain a mapping at the top level")
            merged = _deep_merge(merged, data)
    return merged


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """Flatten nested yaml into `section__key` names understood by pydantic-settings."""
    flat: dict[str, Any] = {}
    for key, value in data.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, prefix=f"{name}__"))
        else:
            flat[name] = value
    return flat


class _YamlConfigSource(PydanticBaseSettingsSource):
    """Lowest-priority settings source backed by the layered yaml files."""

    def __init__(self, settings_cls: type[BaseSettings], env: str) -> None:
        super().__init__(settings_cls)
        self._env = env
        self._data = _flatten(load_yaml_config(env))

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:  # noqa: ARG002
        return self._data.get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return self._data


class Settings(BaseSettings):
    """Strongly-typed settings for the whole backend."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTFORGE_",
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: str = Field(default_factory=lambda: os.getenv("AGENTFORGE_ENV", "local"))

    # app
    app__name: str = "agentforge"
    app__version: str = "0.1.0"
    app__debug: bool = False

    # server
    server__host: str = "0.0.0.0"
    server__port: int = 8000
    server__cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    server__request_timeout_s: int = 120

    # logging
    logging__level: str = "INFO"
    logging__json: bool = True

    # database
    database__url: str = "postgresql+asyncpg://agentforge:agentforge@localhost:5432/agentforge"
    database__pool_size: int = 10
    database__max_overflow: int = 20
    database__echo: bool = False

    # redis
    redis__url: str = "redis://localhost:6379/0"

    # qdrant
    qdrant__url: str = "http://localhost:6333"
    qdrant__embedding_dim: int = 384
    qdrant__embedding_model: str = "BAAI/bge-small-en-v1.5"

    # models
    models__ollama_base_url: str = "http://localhost:11434"
    models__openai_base_url: str = ""
    models__openai_api_key: str = ""
    models__ollama_default_model: str = "qwen2.5:3b-instruct"
    models__default_alias: str = "balanced"
    models__request_timeout_s: int = 120
    models__max_retries: int = 2
    models__backoff_base_s: float = 0.2

    # cache
    cache__llm_exact_ttl_s: int = 3600
    cache__llm_semantic_enabled: bool = False
    cache__llm_semantic_threshold: float = 0.95

    # quota
    quota__enabled: bool = True
    quota__soft_ratio: float = 0.8

    # tools (M3)
    tools__default_timeout_s: float = 10.0
    tools__max_retries: int = 1
    tools__backoff_base_s: float = 0.1
    tools__circuit_threshold: int = 3
    tools__circuit_cooldown_s: float = 10.0
    tools__max_concurrency: int = 8
    tools__file_sandbox_dir: str = ""
    tools__file_max_bytes: int = 262144
    tools__http_allowlist: list[str] = Field(default_factory=list)
    tools__http_timeout_s: float = 10.0
    tools__http_max_bytes: int = 262144
    tools__sql_allowlist: list[str] = Field(default_factory=list)
    tools__kb_default_collection: str = "kb_default"
    tools__kb_score_threshold: float = 0.0
    # OPA sidecar. Empty URL means the in-process rule engine is used.
    tools__opa_url: str = ""
    tools__opa_timeout_s: float = 0.5
    tools__mcp_timeout_s: float = 20.0

    # rag (M4)
    rag__storage_dir: str = ""  # empty -> <repo>/var/kb
    rag__collection_prefix: str = "kb_"
    rag__chunk_strategy: str = "fixed"  # fixed | heading
    rag__chunk_size: int = 800
    rag__chunk_overlap: int = 100
    rag__embedding_alias: str = ""  # empty -> models__default_alias
    rag__embedding_batch_size: int = 32
    rag__embedding_max_retries: int = 3
    rag__top_k: int = 8
    rag__score_threshold: float = 0.0
    rag__fusion: str = "rrf"  # rrf | weighted
    rag__rrf_k: int = 60
    rag__vector_weight: float = 0.6
    rag__fulltext_weight: float = 0.4
    rag__rerank: str = "none"  # none | llm | cross_encoder
    rag__rerank_top_n: int = 8
    rag__rerank_model: str = ""
    rag__query_rewrite: str = "off"  # off | multi_query | hyde
    rag__multi_query_count: int = 3
    rag__injection_scan: bool = True
    rag__max_context_chars: int = 6000
    rag__min_evidence_score: float = 0.0
    rag__ingestion_concurrency: int = 4

    # runtime (M2)
    runtime__default_alias: str = "balanced"
    runtime__max_turns: int = 8
    runtime__timeout_s: float = 60.0
    runtime__temperature: float = 0.2
    runtime__loop_threshold: int = 3
    runtime__history_limit: int = 20
    runtime__max_input_chars: int = 8000
    runtime__context_budget_tokens: int = 4000  # default per-model-call context window

    # memory (M2)
    memory__long_term_enabled: bool = True
    memory__short_term_enabled: bool = False  # Redis cache, opt-in
    memory__short_term_ttl_s: int = 3600
    memory__long_term_max_facts: int = 50

    # temporal (M2 durable execution)
    temporal__enabled: bool = False
    temporal__host: str = "localhost:7233"
    temporal__namespace: str = "default"
    temporal__task_queue: str = "agentforge"
    temporal__run_timeout_s: int = 300

    # observability
    observability__otel_enabled: bool = False
    observability__otel_endpoint: str = "http://localhost:4318"
    observability__otel_service_name: str = "agentforge-backend"
    observability__otel_sample_ratio: float = 1.0
    observability__metrics_enabled: bool = True
    # drift detection thresholds (spec rule 7: no hard-coded pass/fail)
    observability__drift_z_threshold: float = 2.0
    observability__drift_min_samples: int = 20
    observability__drift_rel_threshold: float = 0.2  # 20% relative mean shift
    # alert thresholds (rule 7: configurable)
    observability__alert_error_rate: float = 0.05
    observability__alert_p95_ms: int = 5000
    observability__alert_budget_ratio: float = 0.8
    observability__alert_tool_failure_rate: float = 0.2
    observability__alert_cost_increase_ratio: float = 0.2

    # evals (M6)
    evals__judge_enabled: bool = False
    evals__judge_version: str = "judge-v1"
    evals__rubric_path: str = "prompts/eval-judge/rubric.md"
    evals__storage_dir: str = ""  # empty -> <repo>/var/evals

    # online eval
    online_eval__enabled: bool = True
    online_eval__sample_ratio: float = 0.02

    # sre (M12)
    sre__opa_url: str = ""  # empty -> in-process L0-L3 mirror
    sre__opa_timeout_s: float = 1.0
    sre__auto_remediate: bool = True  # execute allowed L2 actions automatically
    sre__daily_action_quota: int = 5
    sre__lookback_hours: int = 1
    sre__max_hypotheses: int = 3
    sre__webhook_token: str = ""  # when set, Alertmanager must send X-Alertmanager-Token
    sre__tenant: str = ""  # fallback tenant slug for token-less Alertmanager payloads
    sre__kubernetes_enabled: bool = False  # restart/scale require a configured kubectl
    sre__kubectl_timeout_s: float = 20.0

    # retention
    retention__sessions_days: int = 30
    retention__audit_days: int = 0

    # security (secrets only via env; empty defaults are rejected at use time)
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720
    api_key_prefix: str = "af_"
    fernet_key: str = ""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        env = os.getenv("AGENTFORGE_ENV", "local")
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _YamlConfigSource(settings_cls, env),
            file_secret_settings,
        )

    @property
    def config_digest(self) -> str:
        """Deterministic digest of the effective (non-secret) configuration."""
        payload = {
            "env": self.env,
            "version": self.app__version,
            "config": _flatten(load_yaml_config(self.env)),
        }
        blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return "sha256:" + hashlib.sha256(blob).hexdigest()[:32]

    @property
    def is_production(self) -> bool:
        return self.env == "prod"

    @property
    def repo_root(self) -> Path:
        """Absolute path to the repository root (used for sandbox defaults)."""
        return REPO_ROOT


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    settings = Settings()
    if settings.env not in VALID_ENVS:
        raise ValueError(
            f"AGENTFORGE_ENV must be one of {sorted(VALID_ENVS)}, got {settings.env!r}"
        )
    return settings


def reset_settings_cache() -> None:
    """Clear the singleton (used by tests when env changes)."""
    get_settings.cache_clear()
