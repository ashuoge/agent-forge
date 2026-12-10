"""File-backed golden-set storage.

Dataset *metadata* (name, version, item count, source) lives in ``eval_datasets`` so it is
tenant-scoped and queryable; the cases themselves are written as a JSON artifact under the
eval storage directory. Keeping the rows out of the database mirrors how behaviour artifacts
are treated (spec §11.1): the golden set is an artifact a human edits and re-imports, and the
row is only a pointer to its current revision.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from app.core.config import Settings
from app.evals.datasets.loader import cases_from_json
from app.evals.types import EvalCase


def evals_root(settings: Settings) -> Path:
    root = settings.evals__storage_dir or str(settings.repo_root / "var" / "evals")
    return Path(root).resolve()


def dataset_path(settings: Settings, dataset_id: uuid.UUID | str) -> Path:
    return evals_root(settings) / "datasets" / f"{dataset_id}.json"


def save_cases(settings: Settings, dataset_id: uuid.UUID | str, cases: list[EvalCase]) -> Path:
    path = dataset_path(settings, dataset_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"cases": [case.to_dict() for case in cases]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_dataset_cases(settings: Settings, dataset_id: uuid.UUID | str) -> list[EvalCase]:
    path = dataset_path(settings, dataset_id)
    if not path.exists():
        return []
    return cases_from_json(path.read_text(encoding="utf-8"))


def delete_dataset(settings: Settings, dataset_id: uuid.UUID | str) -> None:
    path = dataset_path(settings, dataset_id)
    if path.exists():
        path.unlink()
