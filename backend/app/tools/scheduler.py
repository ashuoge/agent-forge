"""Tool scheduling: timeout, idempotent-only retry, per-tool circuit breaking and a
concurrency cap.

The scheduler wraps a single handler call and normalises every outcome into an
:class:`ExecutionOutcome` whose ``status`` is one of ``success`` / ``failed`` / ``timeout``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.core.logging import get_logger
from app.tools.contracts import ToolExecutionError

logger = get_logger("tools.scheduler")

CIRCUIT_OPEN_ERROR = "circuit_open"


@dataclass
class ExecutionOutcome:
    status: str
    value: Any = None
    error: str | None = None
    latency_ms: int = 0
    attempts: int = 0


class CircuitBreaker:
    """In-process breaker: opens after ``threshold`` consecutive failures, for ``cooldown``."""

    def __init__(
        self, threshold: int, cooldown_s: float, clock: Callable[[], float] = time.monotonic
    ):
        self._threshold = threshold
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}

    def is_open(self, key: str) -> bool:
        opened_at = self._opened_at.get(key)
        if opened_at is None:
            return False
        if self._clock() - opened_at >= self._cooldown_s:
            # Cooldown elapsed: close again and allow a probe.
            self._opened_at.pop(key, None)
            self._failures.pop(key, None)
            return False
        return True

    def record_success(self, key: str) -> None:
        self._failures.pop(key, None)
        self._opened_at.pop(key, None)

    def record_failure(self, key: str) -> None:
        failures = self._failures.get(key, 0) + 1
        self._failures[key] = failures
        if failures >= self._threshold:
            self._opened_at[key] = self._clock()


class ToolScheduler:
    def __init__(
        self,
        *,
        max_retries: int = 1,
        backoff_base_s: float = 0.1,
        circuit_threshold: int = 3,
        circuit_cooldown_s: float = 10.0,
        max_concurrency: int = 8,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._max_retries = max(0, max_retries)
        self._backoff_base_s = backoff_base_s
        self._max_concurrency = max(1, max_concurrency)
        self._sleep = sleep
        self._breaker = CircuitBreaker(circuit_threshold, circuit_cooldown_s)
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def _semaphore(self, key: str) -> asyncio.Semaphore:
        if key not in self._semaphores:
            self._semaphores[key] = asyncio.Semaphore(self._max_concurrency)
        return self._semaphores[key]

    async def run(
        self,
        *,
        tool_name: str,
        timeout_s: float,
        idempotent: bool,
        handler: Callable[[], Awaitable[Any]],
    ) -> ExecutionOutcome:
        if self._breaker.is_open(tool_name):
            return ExecutionOutcome(
                status="failed", error=CIRCUIT_OPEN_ERROR, latency_ms=0, attempts=0
            )

        attempts = self._max_retries + 1 if idempotent else 1
        start = time.perf_counter()
        status, error, value = "failed", "unknown error", None

        async with self._semaphore(tool_name):
            for attempt in range(1, attempts + 1):
                try:
                    value = await asyncio.wait_for(handler(), timeout=timeout_s)
                    self._breaker.record_success(tool_name)
                    return ExecutionOutcome(
                        status="success",
                        value=value,
                        latency_ms=self._elapsed(start),
                        attempts=attempt,
                    )
                except TimeoutError:
                    status, error = "timeout", f"tool exceeded {timeout_s}s"
                except ToolExecutionError as exc:
                    status, error = "failed", str(exc)
                except Exception as exc:  # noqa: BLE001 - boundary: record, never swallow silently
                    logger.exception("tool handler raised", extra={"tool": tool_name})
                    status, error = "failed", f"{type(exc).__name__}: {exc}"
                if attempt < attempts:
                    await self._sleep(self._backoff_base_s * attempt)

        self._breaker.record_failure(tool_name)
        return ExecutionOutcome(
            status=status,
            value=value,
            error=error,
            latency_ms=self._elapsed(start),
            attempts=attempts,
        )

    @staticmethod
    def _elapsed(start: float) -> int:
        return int((time.perf_counter() - start) * 1000)
