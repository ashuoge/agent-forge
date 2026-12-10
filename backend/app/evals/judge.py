"""LLM-as-judge grading and human-agreement calibration.

The judge prompt is an *artifact* (``prompts/eval-judge/rubric.md``) loaded at runtime — it is
never hard-coded here (spec §11.1). The judge returns strict JSON, which we parse defensively:
a malformed response degrades to a failed verdict rather than raising.

Calibration answers the question "should we trust this judge?": given a set of human labels
and the judge's labels for the same items we compute Cohen's kappa. A judge may only be
promoted to production when kappa ≥ 0.6 (spec M6), and the version must be re-calibrated
whenever the rubric changes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.gateway.providers.base import ChatMessage

logger = get_logger("evals.judge")

DEFAULT_RUBRIC = Path("prompts") / "eval-judge" / "rubric.md"
PASS_THRESHOLD = 0.5
KAPPA_THRESHOLD = 0.6

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class JudgeVerdict:
    score: float
    label: str
    rationale: str = ""
    raw: str = ""
    faithful: bool | None = None

    @property
    def passed(self) -> bool:
        return self.score >= PASS_THRESHOLD


@dataclass
class CalibrationResult:
    kappa: float
    agreement: float
    n: int
    passed: bool
    labels: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kappa": self.kappa,
            "agreement": self.agreement,
            "n": self.n,
            "passed": self.passed,
            "labels": list(self.labels),
        }


def load_rubric(repo_root: Path, name: str | Path = DEFAULT_RUBRIC) -> str:
    """Read a judge rubric from the behaviour/prompt artifact directory."""
    path = Path(name)
    if not path.is_absolute():
        path = repo_root / path
    return path.read_text(encoding="utf-8")


def render_prompt(rubric: str, *, question: str, expected: str, actual: str) -> str:
    """Fill the rubric template. Unknown placeholders are left untouched and cannot crash."""
    return (
        rubric.replace("{question}", question)
        .replace("{expected}", expected)
        .replace("{actual}", actual)
    )


class LLMJudge:
    """Grades answers with the model gateway (never a provider SDK directly)."""

    def __init__(
        self,
        gateway: Any,
        *,
        rubric: str,
        version: str = "judge-v1",
        alias: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 512,
    ) -> None:
        self._gateway = gateway
        self._rubric = rubric
        self._version = version
        self._alias = alias
        self._temperature = temperature
        self._max_tokens = max_tokens

    @property
    def version(self) -> str:
        return self._version

    async def grade(self, *, question: str, expected: str, actual: str) -> JudgeVerdict:
        prompt = render_prompt(
            self._rubric, question=question, expected=expected or "", actual=actual or ""
        )
        outcome = await self._gateway.complete(
            [ChatMessage(role="user", content=prompt)],
            alias=self._alias,
            temperature=self._temperature,
            max_tokens=self._max_tokens,
        )
        return parse_verdict(getattr(outcome, "text", "") or "")


def parse_verdict(raw: str) -> JudgeVerdict:
    """Parse a judge response into a verdict; malformed output becomes a failed verdict."""
    match = _JSON_BLOCK.search(raw or "")
    if not match:
        return JudgeVerdict(score=0.0, label="fail", rationale="unparseable judge output", raw=raw)
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError:
        return JudgeVerdict(score=0.0, label="fail", rationale="invalid judge json", raw=raw)
    try:
        score = float(payload.get("score", 0.0))
    except (TypeError, ValueError):
        score = 0.0
    score = min(1.0, max(0.0, score))
    label = str(payload.get("label") or ("pass" if score >= PASS_THRESHOLD else "fail"))
    faithful = payload.get("faithful")
    faithful = bool(faithful) if faithful is not None else None
    return JudgeVerdict(
        score=score,
        label=label,
        rationale=str(payload.get("rationale", "")),
        raw=raw,
        faithful=faithful,
    )


# --------------------------------------------------------------------------- calibration


def cohens_kappa(human: Sequence[str], judge: Sequence[str]) -> float:
    """Cohen's kappa for two raters over categorical labels.

    Returns 0.0 when the raters never agree beyond chance is undefined (``pe == 1``).
    """
    if len(human) != len(judge):
        raise ValueError("human and judge label lists must be the same length")
    n = len(human)
    if n == 0:
        return 0.0
    labels = sorted(set(human) | set(judge))
    counts = {label: [0, 0] for label in labels}
    for h, j in zip(human, judge, strict=True):
        counts[h][0] += 1
        counts[j][1] += 1
    observed = sum(1 for h, j in zip(human, judge, strict=True) if h == j) / n
    expected = sum((counts[label][0] / n) * (counts[label][1] / n) for label in labels)
    if expected >= 1.0:
        return 1.0 if observed >= 1.0 else 0.0
    return (observed - expected) / (1 - expected)


def calibrate(
    human: Sequence[str], judge: Sequence[str], *, threshold: float = KAPPA_THRESHOLD
) -> CalibrationResult:
    """Compute kappa and whether the judge may be promoted."""
    kappa = cohens_kappa(human, judge)
    agreement = (
        sum(1 for h, j in zip(human, judge, strict=True) if h == j) / len(human) if human else 0.0
    )
    labels = sorted(set(human) | set(judge))
    return CalibrationResult(
        kappa=round(kappa, 4),
        agreement=round(agreement, 4),
        n=len(human),
        passed=kappa >= threshold,
        labels=labels,
    )
