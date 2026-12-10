"""Routing strategies over an alias' candidate models.

The strategy only orders candidates; it never performs the call. That keeps the routing
decision observable (recorded on the route decision and, later, on the trace) and
separate from execution/fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.gateway.alias import AliasResolution, ModelOption

# Local backends are assumed to have lower latency than remote ones; within a tier we
# prefer precision-tuned (*:7b etc.) over the smallest model only via price/capability.
_PROVIDER_LATENCY_RANK = {"ollama": 0, "openai": 1, "bedrock": 2}


class RouteStrategy(StrEnum):
    COST_FIRST = "cost_first"
    LATENCY_FIRST = "latency_first"
    CAPABILITY = "capability"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class RouteDecision:
    strategy: str
    alias: str
    chosen: str
    reason: str
    candidates: tuple[str, ...]


class Router:
    def __init__(self, strategy: RouteStrategy) -> None:
        self._strategy = strategy

    def order(
        self,
        resolution: AliasResolution,
        required_capabilities: tuple[str, ...] = (),
    ) -> tuple[list[ModelOption], RouteDecision]:
        options = list(resolution.options)
        reason = "alias_default_order"

        if self._strategy is RouteStrategy.COST_FIRST:
            options.sort(key=lambda o: o.unit_price)
            reason = "lowest_unit_price_first"
        elif self._strategy is RouteStrategy.LATENCY_FIRST:
            options.sort(key=lambda o: _PROVIDER_LATENCY_RANK.get(o.provider, 99))
            reason = "local_provider_first"
        elif self._strategy is RouteStrategy.CAPABILITY:
            matching = [
                o for o in options if set(required_capabilities).issubset(o.capability_tags)
            ]
            if matching:
                options = matching
                reason = "capability_match"
            else:
                reason = "no_capability_match_fell_back_to_all"

        chosen = options[0] if options else resolution.primary
        decision = RouteDecision(
            strategy=self._strategy.value,
            alias=resolution.alias,
            chosen=chosen.name,
            reason=reason,
            candidates=tuple(o.name for o in options),
        )
        return options, decision
