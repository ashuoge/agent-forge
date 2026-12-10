#!/usr/bin/env python
"""Daily drift report (M7).

Compares the distribution of live signals (prompt length, latency, tool status) between a
recent window and the preceding window, and writes ``docs/drift-report.md``. The statistics
and thresholds come from :mod:`app.observability.drift`; thresholds are configurable via the
``observability__drift_*`` settings, never hard-coded here.

Usage:
    python scripts/drift_report.py                      # query the last 24h vs the 24h before
    python scripts/drift_report.py --days 7 --out docs/drift-report.md
    python scripts/drift_report.py --input samples.json # offline distributions
    python scripts/drift_report.py --strict             # exit 2 when a critical drift is found

``samples.json`` shape: ``{"baseline": {"query_length": [...]}, "current": {...}}``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.observability import drift as drift_mod  # noqa: E402

DEFAULT_OUT = REPO_ROOT / "docs" / "drift-report.md"


def _collect_from_db(days: int) -> dict[str, tuple[list[float], list[float]]]:
    """Pull latency / prompt-length samples from ``llm_calls`` for two adjacent windows."""
    from app.core.database import dispose_engine, get_session_factory
    from app.models import LlmCall
    from sqlalchemy import select

    now = datetime.now(UTC)
    recent_start = now - timedelta(days=days)
    baseline_start = recent_start - timedelta(days=days)

    async def _query() -> dict[str, tuple[list[float], list[float]]]:
        factory = get_session_factory()
        async with factory() as session:
            rows = (
                await session.execute(
                    select(LlmCall.created_at, LlmCall.latency_ms, LlmCall.prompt_tokens).where(
                        LlmCall.created_at >= baseline_start
                    )
                )
            ).all()
        baseline_latency: list[float] = []
        current_latency: list[float] = []
        baseline_prompt: list[float] = []
        current_prompt: list[float] = []
        for created_at, latency_ms, prompt_tokens in rows:
            bucket = current_latency if created_at >= recent_start else baseline_latency  # noqa: E501
            prompt_bucket = current_prompt if created_at >= recent_start else baseline_prompt
            bucket.append(float(latency_ms or 0))
            prompt_bucket.append(float(prompt_tokens or 0))
        await dispose_engine()
        return {
            "latency_ms": (baseline_latency, current_latency),
            "query_length": (baseline_prompt, current_prompt),
        }

    return asyncio.run(_query())


def _load_input(path: Path) -> dict[str, tuple[list[float], list[float]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    baseline = payload.get("baseline") or {}
    current = payload.get("current") or {}
    return {
        name: (
            [float(v) for v in baseline.get(name, [])],
            [float(v) for v in current.get(name, [])],
        )
        for name in set(baseline) | set(current)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1, help="window size in days (default 1)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="report path")
    parser.add_argument("--input", default=None, help="offline JSON with baseline/current samples")
    parser.add_argument("--strict", action="store_true", help="exit 2 on critical drift")
    args = parser.parse_args(argv)

    settings = get_settings()
    samples = _load_input(Path(args.input)) if args.input else _collect_from_db(args.days)
    signals = drift_mod.detect_all(
        samples,
        z_threshold=settings.observability__drift_z_threshold,
        min_samples=settings.observability__drift_min_samples,
        rel_threshold=settings.observability__drift_rel_threshold,
    )
    body = drift_mod.format_report(signals)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out.write_text(f"# Drift report — {timestamp}\n\n```\n{body}\n```\n", encoding="utf-8")
    print(body)
    print(f"\nreport: {out}")
    if args.strict and drift_mod.has_critical(signals):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
