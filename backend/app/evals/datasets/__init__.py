"""Golden-set datasets: import (JSON/JSONL/CSV), storage and versioning helpers."""

from __future__ import annotations

from app.evals.datasets.loader import (
    case_from_mapping,
    cases_from_csv,
    cases_from_json,
    cases_from_jsonl,
    cases_from_records,
    cases_to_records,
    load_cases,
    load_cases_from_text,
)
from app.evals.datasets.store import (
    dataset_path,
    delete_dataset,
    evals_root,
    load_dataset_cases,
    save_cases,
)

__all__ = [
    "case_from_mapping",
    "cases_from_csv",
    "cases_from_json",
    "cases_from_jsonl",
    "cases_from_records",
    "cases_to_records",
    "load_cases",
    "load_cases_from_text",
    "dataset_path",
    "delete_dataset",
    "evals_root",
    "load_dataset_cases",
    "save_cases",
]
