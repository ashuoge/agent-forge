"""Query rewriting strategies (switchable).

``off`` passes the query through unchanged; ``multi_query`` asks the model for alternative
phrasings (recall booster); ``hyde`` asks for a hypothetical answer passage that is embedded
instead of the bare question. All variants keep the original query so no recall is lost.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger("rag.query_rewrite")

REWRITERS = ("off", "multi_query", "hyde")


class QueryRewriter(ABC):
    name: str = "off"

    @abstractmethod
    async def rewrite(self, query: str) -> list[str]:
        """Return the list of queries to retrieve with (always includes the original)."""


class NoOpRewriter(QueryRewriter):
    name = "off"

    async def rewrite(self, query: str) -> list[str]:
        return [query]


class _GatewayRewriter(QueryRewriter):
    def __init__(self, gateway: Any, *, alias: str | None = None) -> None:
        self._gateway = gateway
        self._alias = alias

    async def _complete(self, prompt: str) -> str:
        from app.gateway.providers.base import ChatMessage

        outcome = await self._gateway.complete(
            [ChatMessage(role="user", content=prompt)], alias=self._alias, temperature=0.2
        )
        return outcome.text


class MultiQueryRewriter(_GatewayRewriter):
    name = "multi_query"

    def __init__(self, gateway: Any, *, count: int = 3, alias: str | None = None) -> None:
        super().__init__(gateway, alias=alias)
        self._count = max(1, count)

    async def rewrite(self, query: str) -> list[str]:
        prompt = (
            f"Rewrite the question below in {self._count} different ways to improve keyword "
            "and semantic search. Return one rewrite per line, no numbering, no preamble.\n\n"
            f"Question: {query}"
        )
        text = await self._complete(prompt)
        variants = [line.strip(" -\t") for line in text.splitlines() if line.strip()]
        return _dedupe([query, *variants])[: self._count + 1]


class HydeRewriter(_GatewayRewriter):
    name = "hyde"

    def __init__(self, gateway: Any, *, alias: str | None = None) -> None:
        super().__init__(gateway, alias=alias)

    async def rewrite(self, query: str) -> list[str]:
        prompt = (
            "Write a short, factual passage that would answer the question below, as if it "
            "were excerpted from a reference document. Do not add commentary.\n\n"
            f"Question: {query}"
        )
        hypothetical = (await self._complete(prompt)).strip()
        return _dedupe([query, hypothetical]) if hypothetical else [query]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        normalised = value.strip()
        if normalised and normalised not in seen:
            seen.add(normalised)
            ordered.append(normalised)
    return ordered


def build_rewriter(settings: Settings, gateway: Any | None) -> QueryRewriter:
    choice = (settings.rag__query_rewrite or "off").lower()
    if choice == "multi_query" and gateway is not None:
        return MultiQueryRewriter(gateway, count=settings.rag__multi_query_count)
    if choice == "hyde" and gateway is not None:
        return HydeRewriter(gateway)
    if choice in {"multi_query", "hyde"} and gateway is None:
        logger.warning("rag.query_rewrite=%s requires a model gateway; using off", choice)
    return NoOpRewriter()
