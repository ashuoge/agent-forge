"""Short-term memory: a Redis write-through cache of the most recent messages per session.

Postgres (``SessionService.history``) is the source of truth; Redis is a fast prefetch for
hot sessions. Every operation is best-effort: a Redis outage must never break the agent run.
When Redis is disabled (``memory.short_term_enabled=false`` or no client), this is a no-op.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.logging import get_logger

log = get_logger(__name__)


class ShortTermMemory:
    def __init__(self, redis: Any | None, *, ttl_s: int = 3600, prefix: str = "stm:"):
        self._redis = redis
        self._ttl_s = ttl_s
        self._prefix = prefix

    @property
    def enabled(self) -> bool:
        return self._redis is not None

    def _key(self, session_id: str) -> str:
        return f"{self._prefix}{session_id}"

    async def append(self, session_id: str, role: str, content: str) -> None:
        if not self.enabled:
            return
        try:
            payload = json.dumps({"role": role, "content": content}, ensure_ascii=False)
            pipe = self._redis.pipeline()
            pipe.rpush(self._key(session_id), payload)
            pipe.ltrim(self._key(session_id), -50, -1)
            pipe.expire(self._key(session_id), self._ttl_s)
            await pipe.execute()
        except Exception:  # pragma: no cover - best-effort
            log.debug("short_term.append failed", extra={"session_id": session_id})

    async def recent(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        try:
            raw = await self._redis.lrange(self._key(session_id), -limit, -1)
            messages: list[dict[str, Any]] = []
            for item in raw or []:
                try:
                    messages.append(json.loads(item))
                except json.JSONDecodeError:
                    continue
            return messages
        except Exception:  # pragma: no cover - best-effort
            log.debug("short_term.recent failed", extra={"session_id": session_id})
            return []
