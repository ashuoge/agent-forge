#!/usr/bin/env python
"""Reproducible load test for the NFR throughput targets (spec §8).

Two zero-model endpoints are measured so the number does not depend on an external model:

* ``health`` — ``GET /healthz`` (process + middleware overhead)
* ``tool``   — ``POST /api/v1/tools/{calculator}/test`` through auth, ACL, policy, validation
  and audit (the "mock" path in the NFR table)

Example (against a locally running backend seeded with ``scripts/seed_dev.py``):

    python scripts/loadtest.py --endpoint tool --requests 500 --concurrency 20

The command exits non-zero when the error rate exceeds ``--max-error-rate`` or the measured
QPS is below ``--min-qps`` (when supplied), so it can gate CI. It never reports a model
throughput number: that requires a running Ollama/OpenAI endpoint.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import sys
import time
from dataclasses import dataclass, field

import httpx

DEFAULT_BASE = "http://127.0.0.1:8000"


@dataclass
class Stats:
    latencies_ms: list[float] = field(default_factory=list)
    errors: int = 0
    status_counts: dict[int, int] = field(default_factory=dict)

    def add(self, latency_ms: float, status: int | None) -> None:
        self.latencies_ms.append(latency_ms)
        if status is None or status >= 400:
            self.errors += 1
        if status is not None:
            self.status_counts[status] = self.status_counts.get(status, 0) + 1


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(math.ceil((pct / 100) * len(ordered))) - 1))
    return ordered[index]


async def _login(client: httpx.AsyncClient, args: argparse.Namespace) -> dict[str, str]:
    res = await client.post(
        f"{args.base_url}/api/v1/auth/login",
        json={"email": args.email, "password": args.password, "tenant": args.tenant},
    )
    res.raise_for_status()
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _resolve_tool(
    client: httpx.AsyncClient, args: argparse.Namespace, headers: dict[str, str]
) -> str:
    res = await client.get(f"{args.base_url}/api/v1/tools?size=100", headers=headers)
    res.raise_for_status()
    for item in res.json()["items"]:
        if item["name"] == args.tool:
            return str(item["id"])
    raise SystemExit(f"tool {args.tool!r} not found; run scripts/seed_dev.py first")


async def _one(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    headers: dict[str, str],
    tool_id: str | None,
) -> tuple[float, int | None]:
    started = time.perf_counter()
    try:
        if args.endpoint == "health":
            res = await client.get(f"{args.base_url}/healthz")
        else:
            res = await client.post(
                f"{args.base_url}/api/v1/tools/{tool_id}/test",
                json={"args": {"expression": "(1 + 2) * 3"}},
                headers=headers,
            )
        return (time.perf_counter() - started) * 1000, res.status_code
    except httpx.HTTPError:
        return (time.perf_counter() - started) * 1000, None


async def _worker(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    headers: dict[str, str],
    tool_id: str | None,
    count: int,
    stats: Stats,
) -> None:
    for _ in range(count):
        latency, status = await _one(client, args, headers, tool_id)
        stats.add(latency, status)


async def run(args: argparse.Namespace) -> int:
    limits = httpx.Limits(
        max_connections=args.concurrency * 2, max_keepalive_connections=args.concurrency
    )
    async with httpx.AsyncClient(timeout=args.timeout, limits=limits) as client:
        headers = await _login(client, args)
        tool_id = await _resolve_tool(client, args, headers) if args.endpoint == "tool" else None
        for _ in range(args.warmup):
            await _one(client, args, headers, tool_id)

        stats = Stats()
        per_worker = math.ceil(args.requests / args.concurrency)
        started = time.perf_counter()
        await asyncio.gather(
            *[
                _worker(client, args, headers, tool_id, per_worker, stats)
                for _ in range(args.concurrency)
            ]
        )
        elapsed = time.perf_counter() - started

    total = len(stats.latencies_ms)
    qps = total / elapsed if elapsed > 0 else 0.0
    error_rate = stats.errors / total if total else 1.0
    p50 = statistics.median(stats.latencies_ms) if stats.latencies_ms else 0.0

    print(f"endpoint      : {args.endpoint}")
    print(f"requests      : {total} (concurrency {args.concurrency})")
    print(f"duration      : {elapsed:.2f}s")
    print(f"qps           : {qps:.1f}")
    print(f"error rate    : {error_rate:.2%}")
    print(f"latency p50   : {p50:.1f} ms")
    print(f"latency p95   : {_percentile(stats.latencies_ms, 95):.1f} ms")
    print(f"latency p99   : {_percentile(stats.latencies_ms, 99):.1f} ms")
    print(f"status counts : {dict(sorted(stats.status_counts.items()))}")

    failed = error_rate > args.max_error_rate or (args.min_qps is not None and qps < args.min_qps)
    print(f"verdict       : {'FAIL' if failed else 'PASS'}")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--endpoint", choices=("health", "tool"), default="tool")
    parser.add_argument("--tool", default="calculator")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--max-error-rate", type=float, default=0.01)
    parser.add_argument("--min-qps", type=float, default=None)
    parser.add_argument("--email", default="owner@agentforge.local")
    parser.add_argument("--password", default="agentforge123")
    parser.add_argument("--tenant", default="default")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.requests < 1 or args.concurrency < 1:
        raise SystemExit("--requests and --concurrency must be positive")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
