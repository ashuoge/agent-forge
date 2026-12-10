"""Online evaluation: sampling, the review queue and promotion to the golden set.

In production a small percentage of live requests is sampled (default 1–5%) and scored
asynchronously; the rolling score feeds dashboards and the drift detector (M7). Any sampled
interaction — usually one a user marked as bad — can be promoted into a golden-set dataset in
one step, closing the loop from production back to offline evaluation (spec M6.6).

The queue is file-backed (``<evals_root>/online/{tenant}.jsonl``) so it needs no schema change
and stays easy to inspect; the scoring itself reuses :mod:`app.evals.judge`.
"""

from __future__ import annotations

import json
import random
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import Settings
from app.evals.datasets.store import evals_root, load_dataset_cases, save_cases
from app.evals.types import EvalCase

DEFAULT_SAMPLE_RATIO = 0.02


@dataclass
class OnlineSample:
    id: str
    question: str
    answer: str = ""
    refused: bool = False
    session_id: str | None = None
    trace_id: str = ""
    score: float | None = None
    feedback: str | None = None  # thumbs_down | thumbs_up | None
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_case(self) -> EvalCase:
        return EvalCase(
            question=self.question,
            expected=None,
            source="production",
            metadata={"trace_id": self.trace_id, "session_id": self.session_id},
        )


def should_sample(ratio: float, *, rng: random.Random | None = None) -> bool:
    """Return True for an interaction that should be sampled for online scoring."""
    if ratio <= 0:
        return False
    if ratio >= 1:
        return True
    rng = rng or random.Random()
    return rng.random() < ratio


class OnlineEvalStore:
    """A tiny append-only queue of sampled interactions for one tenant."""

    def __init__(self, settings: Settings, tenant_id: str | uuid.UUID) -> None:
        self._settings = settings
        self._tenant = str(tenant_id)

    @property
    def path(self) -> Path:
        return evals_root(self._settings) / "online" / f"{self._tenant}.jsonl"

    def enqueue(self, sample: OnlineSample) -> OnlineSample:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(sample), ensure_ascii=False) + "\n")
        return sample

    def list(self, *, limit: int = 50) -> list[OnlineSample]:
        samples = list(self._iter())
        samples.reverse()  # newest first
        return samples[:limit]

    def get(self, sample_id: str) -> OnlineSample | None:
        for sample in self._iter():
            if sample.id == sample_id:
                return sample
        return None

    def score(
        self, sample_id: str, *, score: float, feedback: str | None = None
    ) -> OnlineSample | None:
        """Rewrite the queue with the updated sample (small queues make this fine)."""
        samples = list(self._iter())
        updated: OnlineSample | None = None
        for sample in samples:
            if sample.id == sample_id:
                sample.score = score
                if feedback is not None:
                    sample.feedback = feedback
                updated = sample
                break
        if updated is None:
            return None
        self._rewrite(samples)
        return updated

    def _iter(self) -> Iterator[OnlineSample]:
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload.pop("_", None)
            yield OnlineSample(**payload)

    def _rewrite(self, samples: list[OnlineSample]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as handle:
            for sample in samples:
                handle.write(json.dumps(asdict(sample), ensure_ascii=False) + "\n")


def promote_to_dataset(
    settings: Settings,
    *,
    tenant_id: str | uuid.UUID,
    dataset_id: str | uuid.UUID,
    sample: OnlineSample,
    expected: str | None = None,
    relevant_doc_ids: list[str] | None = None,
    tags: list[str] | None = None,
) -> EvalCase:
    """Append one online sample to an existing golden set and persist it."""
    dataset_uuid = uuid.UUID(str(dataset_id))
    cases = load_dataset_cases(settings, dataset_uuid)
    case = EvalCase(
        question=sample.question,
        expected=expected,
        relevant_doc_ids=list(relevant_doc_ids or []),
        tags=list(tags or (["from-production"] if sample.feedback == "thumbs_down" else [])),
        source="production",
        metadata={"trace_id": sample.trace_id, "session_id": sample.session_id},
    )
    cases.append(case)
    save_cases(settings, dataset_uuid, cases)
    return case


def new_sample(
    *,
    question: str,
    answer: str = "",
    refused: bool = False,
    session_id: str | None = None,
    trace_id: str = "",
    feedback: str | None = None,
) -> OnlineSample:
    return OnlineSample(
        id=uuid.uuid4().hex,
        question=question,
        answer=answer,
        refused=refused,
        session_id=session_id,
        trace_id=trace_id,
        feedback=feedback,
    )


__all__ = [
    "OnlineEvalStore",
    "OnlineSample",
    "new_sample",
    "promote_to_dataset",
    "should_sample",
]
