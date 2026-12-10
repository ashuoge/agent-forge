"""Golden-set import: JSON, JSONL and CSV.

A golden set is a list of :class:`~app.evals.types.EvalCase`. The loader accepts the three
formats a human is likely to author (a JSON array, a JSONL file, or a spreadsheet CSV) and
normalises them into the same shape. Column names are lower-cased and whitespace-insensitive
so ``Relevant Doc IDs`` and ``relevant_doc_ids`` are treated identically.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from app.core.exceptions import ValidationError
from app.evals.types import EvalCase

_MULTI_SEPARATORS = ("|", ";", ",")
_QUESTION_KEYS = ("question", "query", "q", "input")
_EXPECTED_KEYS = ("expected", "answer", "reference", "gold", "output")
_RELEVANT_KEYS = ("relevant_doc_ids", "relevant_docs", "doc_ids", "context", "contexts")
_TAG_KEYS = ("tags", "labels", "categories")
_SOURCE_KEYS = ("source", "origin")
_KNOWN_KEYS = set(_QUESTION_KEYS + _EXPECTED_KEYS + _RELEVANT_KEYS + _TAG_KEYS + _SOURCE_KEYS)


def _normalise_key(key: str) -> str:
    return key.strip().lower().replace(" ", "_").replace("-", "_")


def _pick(row: Mapping[str, object], keys: Iterable[str]) -> object | None:
    normalised = {_normalise_key(str(k)): v for k, v in row.items()}
    for key in keys:
        if key in normalised and normalised[key] not in (None, ""):
            return normalised[key]
    return None


def _as_list(value: object | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    text = str(value)
    for separator in _MULTI_SEPARATORS:
        if separator in text:
            return [part.strip() for part in text.split(separator) if part.strip()]
    return [text.strip()] if text.strip() else []


def case_from_mapping(row: Mapping[str, object]) -> EvalCase:
    question = _pick(row, _QUESTION_KEYS)
    if question is None or not str(question).strip():
        raise ValidationError("every eval case needs a 'question'", code="invalid_case")
    expected = _pick(row, _EXPECTED_KEYS)
    source = _pick(row, _SOURCE_KEYS)
    # Preserve any extra columns (e.g. candidate ``contexts``, custom tags) as metadata so
    # golden sets authored as spreadsheets/JSONL can carry the passages a local target ranks.
    metadata: dict[str, object] = {}
    for key, value in row.items():
        norm = _normalise_key(str(key))
        if norm in _KNOWN_KEYS:
            continue
        if norm == "metadata" and isinstance(value, Mapping):
            metadata.update({str(k): v for k, v in value.items()})
        else:
            metadata[norm] = value
    return EvalCase(
        question=str(question).strip(),
        expected=None if expected is None else str(expected),
        relevant_doc_ids=_as_list(_pick(row, _RELEVANT_KEYS)),
        tags=_as_list(_pick(row, _TAG_KEYS)),
        source=str(source) if source else "hand",
        metadata=metadata,
    )


def cases_from_records(records: Iterable[Mapping[str, object]]) -> list[EvalCase]:
    return [case_from_mapping(record) for record in records]


def cases_from_json(text: str) -> list[EvalCase]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"invalid JSON dataset: {exc}", code="invalid_dataset") from exc
    if isinstance(payload, dict):
        payload = payload.get("cases") or payload.get("items") or []
    if not isinstance(payload, list):
        raise ValidationError(
            "JSON dataset must be a list or {cases: [...]}", code="invalid_dataset"
        )
    return cases_from_records(payload)


def cases_from_jsonl(text: str) -> list[EvalCase]:
    records: list[Mapping[str, object]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValidationError(f"invalid JSONL line: {exc}", code="invalid_dataset") from exc
    return cases_from_records(records)


def cases_from_csv(text: str) -> list[EvalCase]:
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError("CSV dataset has no header row", code="invalid_dataset")
    return cases_from_records(list(reader))


def load_cases_from_text(text: str, *, fmt: str) -> list[EvalCase]:
    fmt = fmt.lower().lstrip(".")
    if fmt in ("json",):
        return cases_from_json(text)
    if fmt in ("jsonl", "ndjson"):
        return cases_from_jsonl(text)
    if fmt in ("csv",):
        return cases_from_csv(text)
    raise ValidationError(f"unsupported dataset format: {fmt!r}", code="invalid_dataset")


def load_cases(path: str | Path) -> list[EvalCase]:
    file_path = Path(path)
    if not file_path.exists():
        raise ValidationError(f"dataset file not found: {file_path}", code="dataset_not_found")
    suffix = file_path.suffix.lstrip(".") or "jsonl"
    return load_cases_from_text(file_path.read_text(encoding="utf-8"), fmt=suffix)


def cases_to_records(cases: Iterable[EvalCase]) -> list[dict[str, object]]:
    return [case.to_dict() for case in cases]
