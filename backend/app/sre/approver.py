"""SRE action levels and authorization (M12).

``policies/sre_actions.rego`` is the authority. :class:`SreApprover` mirrors it for
in-process evaluation (tests, local runs, and a fallback when the OPA sidecar is down);
:class:`OpaSreApprover` calls the sidecar and downgrades to the mirror with an explicit
``builtin_fallback`` source when the sidecar cannot be reached.

Nothing in this module executes an action — it only decides the level and whether the
platform is allowed to execute it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger("sre.approver")

LEVELS = ("L0", "L1", "L2", "L3")

READ_ONLY_ACTIONS = frozenset(
    {"read_trace", "read_logs", "read_metrics", "read_changes", "read_sli", "read_incident"}
)
SUGGEST_ACTIONS = frozenset({"suggest_runbook", "propose_ticket"})
LOW_RISK_ACTIONS = frozenset(
    {
        "restart_pod",
        "scale_replicas",
        "disable_feature_flag",
        "rollback_behavior",
        "shift_traffic",
    }
)
HIGH_RISK_ACTIONS = frozenset(
    {
        "update_config",
        "update_schema",
        "update_policy",
        "delete_data",
        "rotate_secret",
        "modify_network_policy",
    }
)


@dataclass(frozen=True)
class SreDecision:
    """Outcome of the SRE policy stage."""

    allow: bool
    level: str
    execute: bool
    ticket: bool
    rule: str
    reason: str
    source: str = "builtin"

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow": self.allow,
            "level": self.level,
            "execute": self.execute,
            "ticket": self.ticket,
            "rule": self.rule,
            "reason": self.reason,
            "source": self.source,
        }


class SreApprover:
    """In-process mirror of ``policies/sre_actions.rego``."""

    def evaluate(
        self,
        *,
        action: str,
        target: str | None = None,  # noqa: ARG002 - part of the shared contract
        blast_radius: str = "single_service",
        rollback_point: bool = False,
        daily_quota_used: int = 0,
        daily_quota: int = 5,
    ) -> SreDecision:
        if action in READ_ONLY_ACTIONS:
            return SreDecision(
                True, "L0", True, False, "read_only_auto", "read-only diagnostics run automatically"
            )
        if action in SUGGEST_ACTIONS:
            return SreDecision(
                True,
                "L1",
                False,
                False,
                "suggestion_only",
                "advice is generated automatically but never executed",
            )
        if action in HIGH_RISK_ACTIONS:
            return SreDecision(
                False,
                "L3",
                False,
                True,
                "l3_high_risk",
                "L3 action is forbidden for the agent; a human ticket is required",
            )
        if action in LOW_RISK_ACTIONS:
            if blast_radius != "single_service":
                return SreDecision(
                    False,
                    "L2",
                    False,
                    True,
                    "blast_radius_guard",
                    "blast radius exceeds a single service",
                )
            if not rollback_point:
                return SreDecision(
                    False,
                    "L2",
                    False,
                    True,
                    "rollback_point_required",
                    "no rollback point exists for this action",
                )
            if daily_quota_used >= daily_quota:
                return SreDecision(
                    False,
                    "L2",
                    False,
                    True,
                    "daily_quota_exceeded",
                    f"daily automatic-action quota exhausted ({daily_quota_used}/{daily_quota})",
                )
            return SreDecision(
                True,
                "L2",
                True,
                False,
                "low_risk_auto",
                f"low-risk action allowed (quota {daily_quota_used}/{daily_quota})",
            )
        return SreDecision(
            False,
            "L3",
            False,
            True,
            "unknown_action",
            "action is not in the SRE allow-list; ticket required",
        )


class OpaSreApprover:
    """Evaluate ``policies/sre_actions.rego`` through OPA with a fail-safe fallback."""

    def __init__(
        self,
        url: str,
        *,
        timeout_s: float = 1.0,
        fallback: SreApprover | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url.rstrip("/")
        self._timeout_s = timeout_s
        self._fallback = fallback or SreApprover()
        self._transport = transport

    async def evaluate(
        self,
        *,
        action: str,
        target: str | None = None,
        blast_radius: str = "single_service",
        rollback_point: bool = False,
        daily_quota_used: int = 0,
        daily_quota: int = 5,
    ) -> SreDecision:
        payload = {
            "input": {
                "action": action,
                "target": target,
                "blast_radius": blast_radius,
                "rollback_point": rollback_point,
                "daily_quota_used": daily_quota_used,
                "daily_quota": daily_quota,
            }
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{self._url}/v1/data/agentforge/sre/decision", json=payload
                )
            response.raise_for_status()
            result = response.json().get("result") or {}
            level = str(result.get("level") or "")
            if level not in LEVELS:
                raise ValueError(f"OPA returned an invalid level: {level!r}")
            return SreDecision(
                allow=bool(result.get("allow", False)),
                level=level,
                execute=bool(result.get("execute", False)),
                ticket=bool(result.get("ticket", False)),
                rule=str(result.get("rule") or "opa"),
                reason=str(result.get("reason") or ""),
                source="opa",
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("OPA SRE policy unavailable (%s); using built-in levels", exc)
            decision = self._fallback.evaluate(
                action=action,
                target=target,
                blast_radius=blast_radius,
                rollback_point=rollback_point,
                daily_quota_used=daily_quota_used,
                daily_quota=daily_quota,
            )
            return SreDecision(
                allow=decision.allow,
                level=decision.level,
                execute=decision.execute,
                ticket=decision.ticket,
                rule=decision.rule,
                reason=decision.reason,
                source="builtin_fallback",
            )


def build_sre_approver(settings: Settings) -> SreApprover | OpaSreApprover:
    """Return the OPA-backed approver when configured, otherwise the mirror."""
    if settings.sre__opa_url:
        return OpaSreApprover(settings.sre__opa_url, timeout_s=settings.sre__opa_timeout_s)
    return SreApprover()
