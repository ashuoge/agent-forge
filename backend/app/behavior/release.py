"""Behaviour release pipeline (M10 / P2): impact analysis -> eval gates -> staging slot.

Compiling and versioning a behaviour does not by itself change what production traffic
hits. *Releasing* a version means:

1. diff it against the production version to compute the impact surface (capability areas);
2. run the version's eval suite and evaluate the gates declared in the manifest/suite;
3. only when the gates pass, hot-load the version into the requested slot (staging default).

All thresholds live in the suite/manifest YAML, never in code (spec rule 7).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior.registry import BehaviorRegistry
from app.behavior.slots import SlotService
from app.core.config import Settings
from app.core.logging import get_logger
from app.evals.judge import LLMJudge
from app.evals.regression import RegressionOutcome, load_suite, run_suite
from app.evals.runner import EvalTarget
from app.governance.audit import AuditService

log = get_logger(__name__)

#: Map top-level runtime_spec keys to the human capability area they touch.
_CAPABILITY_KEYS: dict[str, str] = {
    "tools": "tools",
    "model": "model",
    "model_alias": "model",
    "prompts": "prompt",
    "system_prompt": "prompt",
    "guardrails": "guardrails",
    "memory": "memory",
    "limits": "limits",
    "evaluation": "evaluation",
}


@dataclass
class ImpactReport:
    changed: list[str] = field(default_factory=list)
    suites: list[str] = field(default_factory=list)
    summary: str = ""


def _changed_keys(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    old = old or {}
    return [key for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)]


def impact_analysis(old_spec: dict[str, Any] | None, new_spec: dict[str, Any]) -> ImpactReport:
    """Map a spec diff to the capability areas touched and the eval suites that cover them."""
    capabilities: list[str] = []
    for key in _changed_keys(old_spec, new_spec):
        label = _CAPABILITY_KEYS.get(key, key)
        if label not in capabilities:
            capabilities.append(label)
    eval_cfg = (new_spec or {}).get("evaluation") or {}
    suite_ref = eval_cfg.get("suite")
    suites = [suite_ref] if suite_ref else []
    summary = (
        f"changed={capabilities} suites={suites}"
        if capabilities
        else "no behaviour changes detected"
    )
    return ImpactReport(changed=capabilities, suites=suites, summary=summary)


@dataclass
class ReleaseResult:
    version_id: str
    agent_id: str
    passed: bool
    promoted: bool
    gate_failures: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    impact: ImpactReport = field(default_factory=ImpactReport)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "agent_id": self.agent_id,
            "passed": self.passed,
            "promoted": self.promoted,
            "gate_failures": self.gate_failures,
            "metrics": self.metrics,
            "impact": {
                "changed": self.impact.changed,
                "suites": self.impact.suites,
                "summary": self.impact.summary,
            },
            "note": self.note,
        }


class BehaviorReleaseService:
    """Run the gate check for a behaviour version and (optionally) promote on success."""

    def __init__(self, session: AsyncSession, *, settings: Settings):
        self._session = session
        self._settings = settings
        self._registry = BehaviorRegistry(session)
        self._slots = SlotService(session)

    async def release(
        self,
        version_id: str | uuid.UUID,
        *,
        target: EvalTarget,
        judge: LLMJudge | None = None,
        env: str = "staging",
        promote: bool = False,
        principal_id: str | None = None,
    ) -> ReleaseResult:
        vid = uuid.UUID(str(version_id)) if not isinstance(version_id, uuid.UUID) else version_id
        version = await self._registry.get_version(vid)
        spec = version.spec_json or {}
        agent_id = version.agent_id

        production = await self._registry.production_version(agent_id)
        old_spec = (
            production.spec_json if production and str(production.id) != str(version.id) else None
        )
        impact = impact_analysis(old_spec, spec)

        result = ReleaseResult(
            version_id=version.id,
            agent_id=agent_id,
            passed=True,
            promoted=False,
            impact=impact,
        )

        eval_cfg = spec.get("evaluation") or {}
        suite_ref = eval_cfg.get("suite")
        if not suite_ref:
            result.note = "no evaluation suite configured for this version; gates skipped"
        else:
            suite = load_suite(
                self._settings.repo_root / suite_ref, repo_root=self._settings.repo_root
            )
            # Manifest-declared gates override the suite-file defaults.
            manifest_gates = eval_cfg.get("gates") or {}
            if manifest_gates:
                merged = dict(suite.gates)
                for gate, thresholds in manifest_gates.items():
                    if thresholds:
                        merged[gate] = dict(thresholds)
                suite.gates = merged
            outcome: RegressionOutcome = await run_suite(suite, target, judge=judge)
            result.metrics = outcome.run.metrics
            if not outcome.gates.passed:
                result.passed = False
                result.gate_failures = [
                    f"{r.gate}: {r.message}" for r in outcome.gates.results if not r.passed
                ]
            else:
                result.note = "all gates passed"

        if result.passed and promote:
            await self._slots.set_slots(agent_id, [(version.id, 100)], env=env)
            result.promoted = True
            result.note = (result.note + "; " if result.note else "") + f"promoted to {env} slot"
            log.info(
                "behavior.release promoted",
                agent_id=agent_id,
                version_id=version.id,
                env=env,
                gates_passed=True,
            )

        await AuditService(self._session).record(
            action="behavior.release",
            object_type="agent_version",
            object_id=str(version.id),
            actor_id=principal_id,
            detail={
                "agent_id": str(agent_id),
                "passed": result.passed,
                "promoted": result.promoted,
                "env": env,
                "impact": impact.changed,
                "suites": impact.suites,
                "gate_failures": result.gate_failures,
            },
        )
        return result
