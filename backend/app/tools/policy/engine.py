"""Tool policy: authorization-plus-parameter constraints, evaluated before execution.

Hard constraint §11.3 requires every tool call to pass an OPA-style policy stage whose
decision is audited. Two implementations share one contract:

* :class:`PolicyEngine` — in-process rules, always available (used in tests and as fallback).
* :class:`OpaPolicyEngine` — calls an OPA sidecar at
  ``POST {tools__opa_url}/v1/data/agentforge/tools/decision`` with
  ``policies/tool_policy.rego`` loaded. If the sidecar is unreachable the built-in rules run
  instead and the decision is marked ``builtin_fallback`` (see ADR 0010).

Both accept ``(tool_name, args, risk_level, agent_id, settings)`` and return a
:class:`PolicyDecision`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger("tools.policy")

_DDL_DML = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|merge|upsert)\b",
    re.IGNORECASE,
)
_FORBIDDEN_PATH = re.compile(r"(^/|\.\.|/etc|/proc|/sys|~)")


@dataclass(frozen=True)
class PolicyDecision:
    """Outcome of the policy stage; ``rule`` names the constraint that fired."""

    allow: bool
    rule: str
    reason: str
    source: str = "builtin"


PolicyRule = Callable[[str, dict, Settings], PolicyDecision | None]


def _sql_read_only(tool: str, args: dict, _settings: Settings) -> PolicyDecision | None:
    if tool != "sql_query":
        return None
    if _DDL_DML.search(str(args.get("sql", ""))):
        return PolicyDecision(False, "sql_read_only", "SQL must not contain DDL/DML")
    return PolicyDecision(True, "sql_read_only", "read-only statement")


def _file_path_guard(tool: str, args: dict, _settings: Settings) -> PolicyDecision | None:
    if tool != "file_read":
        return None
    path = str(args.get("path", ""))
    if _FORBIDDEN_PATH.search(path):
        return PolicyDecision(False, "file_path_guard", "path leaves the sandbox")
    return PolicyDecision(True, "file_path_guard", "path inside sandbox")


def _http_domain_guard(tool: str, args: dict, settings: Settings) -> PolicyDecision | None:
    if tool != "http_fetch":
        return None
    from urllib.parse import urlparse

    from app.tools.builtin.http_fetch import host_is_allowed

    host = urlparse(str(args.get("url", ""))).hostname or ""
    if not host_is_allowed(host, settings.tools__http_allowlist):
        return PolicyDecision(False, "http_domain_guard", "domain not allow-listed")
    return PolicyDecision(True, "http_domain_guard", "domain allow-listed")


DEFAULT_RULES: tuple[PolicyRule, ...] = (_sql_read_only, _file_path_guard, _http_domain_guard)


class PolicyEngine:
    """Evaluates parameter-level constraints; the first denial wins."""

    def __init__(self, rules: tuple[PolicyRule, ...] = DEFAULT_RULES) -> None:
        self._rules = rules

    def evaluate(
        self,
        *,
        tool_name: str,
        args: dict,
        settings: Settings,
        risk_level: str = "low",
        agent_id: Any = None,
    ) -> PolicyDecision:
        for rule in self._rules:
            decision = rule(tool_name, args, settings)
            if decision is None:
                continue
            if not decision.allow:
                return decision
        return PolicyDecision(True, "default_allow", f"risk_level={risk_level}")


class OpaPolicyEngine:
    """Evaluate ``policies/tool_policy.rego`` through an OPA sidecar with a safe fallback."""

    def __init__(
        self,
        url: str,
        *,
        timeout_s: float = 0.5,
        fallback: PolicyEngine | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._timeout_s = timeout_s
        self._fallback = fallback or PolicyEngine()
        self._transport = transport

    async def evaluate(
        self,
        *,
        tool_name: str,
        args: dict,
        settings: Settings,
        risk_level: str = "low",
        agent_id: Any = None,
    ) -> PolicyDecision:
        payload = {
            "input": {
                "tool": tool_name,
                "args": args,
                "risk_level": risk_level,
                "agent_id": str(agent_id) if agent_id is not None else None,
                "settings": {"http_allowlist": list(settings.tools__http_allowlist)},
            }
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{self._url}/v1/data/agentforge/tools/decision", json=payload
                )
            response.raise_for_status()
            result = response.json().get("result") or {}
            allow = bool(result.get("allow", False))
            return PolicyDecision(
                allow=allow,
                rule=str(result.get("rule") or ("default_allow" if allow else "opa_deny")),
                reason=str(result.get("reason") or ""),
                source="opa",
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("OPA unavailable (%s); falling back to built-in tool rules", exc)
            decision = self._fallback.evaluate(
                tool_name=tool_name,
                args=args,
                settings=settings,
                risk_level=risk_level,
                agent_id=agent_id,
            )
            return PolicyDecision(
                allow=decision.allow,
                rule=decision.rule,
                reason=decision.reason,
                source="builtin_fallback",
            )


def build_policy_engine(settings: Settings) -> PolicyEngine | OpaPolicyEngine:
    """Return the OPA sidecar engine when configured, otherwise the in-process rules."""
    if settings.tools__opa_url:
        return OpaPolicyEngine(settings.tools__opa_url, timeout_s=settings.tools__opa_timeout_s)
    return PolicyEngine()
