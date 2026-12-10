"""Context-window budgeting for LLM calls (spec M2 §5).

Before every model call the assembled message list is pruned to a token budget so a long
conversation never blows past the model's context window (or the per-agent
``max_tokens_budget``). Two strategies ship here:

* :func:`trim_messages` / :class:`ContextBudgeter` — the simple, backward-compatible
  "keep the system prompt, drop the oldest turns" guard.
* :class:`LayeredBudgeter` — the production budgeter. Messages are grouped into explicit
  context *layers* (``system`` / ``task`` / ``retrieved`` / ``tool_results`` / ``memory`` /
  ``scratch``), each layer receives a quota of the window, and trimming happens per layer with
  a compact digest of what was removed. This is the "priority trimming, never naive
  truncation" rule from the spec: a chatty conversation can never evict the system prompt, and
  retrieved evidence is sacrificed before the most recent user intent.

Token counts are a heuristic (~4 chars/token) — good enough for a budget guard, not for
exact billing (billing uses the provider-reported usage in ``LlmCall``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: Rough chars-per-token ratio for the budget heuristic.
_CHARS_PER_TOKEN = 4
#: Per-message overhead (role label + structure) counted on top of content.
_MESSAGE_OVERHEAD_TOKENS = 4
#: Maximum characters of an omitted message kept in the per-layer digest.
_DIGEST_CHARS = 160

LAYERS = ("system", "task", "retrieved", "tool_results", "memory", "scratch")

#: Default share of the window per layer. Sums to 1.0; only layers that are present at runtime
#: participate, and the shares are renormalised over the present layers.
DEFAULT_QUOTAS: dict[str, float] = {
    "system": 0.30,
    "task": 0.25,
    "retrieved": 0.20,
    "tool_results": 0.15,
    "memory": 0.07,
    "scratch": 0.03,
}


def estimate_tokens(text: str | None) -> int:
    """Heuristic token estimate; never zero for non-empty text."""
    if not text:
        return 0
    return max(1, len(text) // _CHARS_PER_TOKEN)


def message_tokens(message: dict[str, Any]) -> int:
    return estimate_tokens(message.get("content")) + _MESSAGE_OVERHEAD_TOKENS


def total_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(message_tokens(m) for m in messages)


def trim_messages(
    messages: list[dict[str, Any]],
    budget_tokens: int,
    *,
    system_role: str = "system",
) -> tuple[list[dict[str, Any]], int]:
    """Prune ``messages`` to at most ``budget_tokens``.

    System messages are always kept. The oldest non-system messages are dropped first; the
    trailing (most recent) messages survive so the model still sees the current exchange.

    Returns ``(trimmed_messages, dropped_count)``.
    """
    if budget_tokens <= 0:
        return list(messages), 0
    if total_tokens(messages) <= budget_tokens:
        return list(messages), 0

    kept: list[dict[str, Any]] = []
    system_msgs: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == system_role:
            system_msgs.append(msg)
        else:
            kept.append(msg)

    # Drop oldest non-system messages until the (system + kept) fits the budget.
    dropped = 0
    while kept and (total_tokens(system_msgs) + total_tokens(kept)) > budget_tokens:
        kept.pop(0)
        dropped += 1

    return system_msgs + kept, dropped


class ContextBudgeter:
    """Stateful budgeter bound to one agent's token budget."""

    def __init__(self, budget_tokens: int, *, system_role: str = "system"):
        self.budget_tokens = max(1, int(budget_tokens))
        self.system_role = system_role

    def trim(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        return trim_messages(messages, self.budget_tokens, system_role=self.system_role)

    def fits(self, messages: list[dict[str, Any]]) -> bool:
        return total_tokens(messages) <= self.budget_tokens


# --------------------------------------------------------------------------- layered budget


@dataclass
class TrimReport:
    """What the layered budgeter did, suitable for trace attributes."""

    budget_tokens: int = 0
    before_tokens: int = 0
    after_tokens: int = 0
    dropped: dict[str, int] = field(default_factory=dict)
    layers: dict[str, int] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.dropped)

    def to_dict(self) -> dict[str, Any]:
        return {
            "budget_tokens": self.budget_tokens,
            "before_tokens": self.before_tokens,
            "after_tokens": self.after_tokens,
            "dropped": dict(self.dropped),
            "layers": dict(self.layers),
        }


def classify_layer(message: Mapping[str, Any]) -> str:
    """Map a message to its context layer.

    An explicit ``layer`` key wins (retrieved passages and memory blocks are tagged at
    assembly time); otherwise the role is used.
    """
    explicit = message.get("layer")
    if isinstance(explicit, str) and explicit in LAYERS:
        return explicit
    role = str(message.get("role") or "")
    if role == "system":
        return "system"
    if role == "tool":
        return "tool_results"
    if role in ("user", "assistant"):
        return "task"
    return "scratch"


class LayeredBudgeter:
    """Priority-aware context trimming with per-layer quotas.

    * ``system`` is always retained (never trimmed away).
    * The remaining window is split across the non-system layers that are actually present,
      proportional to their quotas and renormalised.
    * Within a layer the newest messages are kept; the oldest are dropped and replaced by one
      compact digest message so the model still knows earlier material existed.
    * The returned :class:`TrimReport` records per-layer counts for the trace.
    """

    def __init__(
        self,
        budget_tokens: int,
        *,
        quotas: Mapping[str, float] | None = None,
        digest: bool = True,
    ) -> None:
        self.budget_tokens = max(1, int(budget_tokens))
        self.quotas = dict(quotas or DEFAULT_QUOTAS)
        self.digest = digest

    def trim(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], TrimReport]:
        report = TrimReport(
            budget_tokens=self.budget_tokens,
            before_tokens=total_tokens(messages),
        )
        if report.before_tokens <= self.budget_tokens:
            report.after_tokens = report.before_tokens
            report.layers = _count_layers(messages)
            return list(messages), report

        by_layer: dict[str, list[dict[str, Any]]] = {}
        for message in messages:
            by_layer.setdefault(classify_layer(message), []).append(message)
        report.layers = {layer: len(items) for layer, items in by_layer.items()}

        system = by_layer.pop("system", [])
        system_tokens = total_tokens(system)
        remaining = max(0, self.budget_tokens - system_tokens)

        present = {layer: items for layer, items in by_layer.items() if items}
        quota_total = sum(self.quotas.get(layer, 0.05) for layer in present) or 1.0

        kept_system = list(system)
        kept_others: list[dict[str, Any]] = []
        digests: list[dict[str, Any]] = []
        for layer, items in present.items():
            quota = int(remaining * (self.quotas.get(layer, 0.05) / quota_total))
            kept, dropped, clipped = _keep_newest_within(items, quota)
            kept_others.extend(kept)
            if dropped or clipped:
                report.dropped[layer] = len(dropped) + (1 if clipped else 0)
                if dropped and self.digest:
                    digests.append(_digest_message(layer, dropped))

        # Preserve the original relative order of the surviving non-system messages; system
        # messages and the trim digests are pinned to the front of the window.
        survivor_ids = {id(message) for message in kept_others}
        ordered = (
            kept_system
            + digests
            + [
                message
                for message in messages
                if id(message) in survivor_ids and classify_layer(message) != "system"
            ]
        )
        if digests and total_tokens(ordered) > self.budget_tokens:
            # The digests are informative only: drop them rather than blow the window.
            digest_ids = {id(message) for message in digests}
            ordered = [message for message in ordered if id(message) not in digest_ids]

        if total_tokens(ordered) > self.budget_tokens:
            # Hard guarantee: keep the system prompt plus the newest suffix of everything else.
            non_system = [m for m in ordered if classify_layer(m) != "system"]
            kept_rest: list[dict[str, Any]] = []
            for message in reversed(non_system):
                if total_tokens(kept_system + kept_rest + [message]) > self.budget_tokens:
                    break
                kept_rest.append(message)
            ordered = kept_system + list(reversed(kept_rest))

        report.after_tokens = total_tokens(ordered)
        return ordered, report


def _keep_newest_within(
    items: list[dict[str, Any]], quota: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Keep the newest suffix of ``items`` that fits ``quota`` tokens.

    Returns ``(kept, dropped, clipped)`` where ``clipped`` is true when a single oversize
    newest message had to be shortened to fit the layer quota.
    """
    kept: list[dict[str, Any]] = []
    used = 0
    clipped = False
    for message in reversed(items):
        cost = message_tokens(message)
        if kept and used + cost > quota:
            break
        if used + cost > quota and not kept:
            # A single message larger than the whole layer quota: keep a clipped copy rather
            # than dropping the newest evidence entirely.
            kept.append(_clip_message(message, quota))
            clipped = True
            break
        kept.append(message)
        used += cost
    kept.reverse()
    dropped_count = len(items) - len(kept)
    return kept, items[:dropped_count], clipped


def _clip_message(message: dict[str, Any], quota: int) -> dict[str, Any]:
    budget_chars = max(0, (quota - _MESSAGE_OVERHEAD_TOKENS) * _CHARS_PER_TOKEN)
    content = str(message.get("content") or "")
    clipped = dict(message)
    clipped["content"] = content[:budget_chars] + " …[clipped]" if budget_chars else "…[clipped]"
    return clipped


def _digest_message(layer: str, dropped: list[dict[str, Any]]) -> dict[str, Any]:
    last = str(dropped[-1].get("content") or "").replace("\n", " ")[:_DIGEST_CHARS]
    return {
        "role": "system",
        "layer": "scratch",
        "content": (
            f"[context trimmed] {len(dropped)} earlier {layer} message(s) omitted to fit the "
            f"token budget; last omitted content: {last}"
        ),
    }


def _count_layers(messages: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for message in messages:
        layer = classify_layer(message)
        counts[layer] = counts.get(layer, 0) + 1
    return counts
