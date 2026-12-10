"""Execution of L2 SRE actions with dry-run, quota, audit and undo (M12 item 4).

Only actions that :mod:`app.sre.approver` classifies as L0/L1/L2 reach this module.
Every branch records an ``sre_actions`` row plus an audit entry:

* denied (L3 / guard failure)  -> ``result="denied"``, ticket flag in the audit detail
* dry-run                      -> ``result="planned"``, state untouched
* executed                     -> ``result="success"``, reversible with an undo payload
* undo                         -> a new ``undo:<action>`` row pointing back

Behaviour rollback and traffic shift are fully in-process (slot rewrites, no restart).
Pod restart / replica scaling require a configured Kubernetes executor
(``sre__kubernetes_enabled``); when it is absent the action is turned into a ticket
instead of pretending to have run.
"""

from __future__ import annotations

import inspect
import shutil
import subprocess  # noqa: S404 - the Kubernetes executor is explicitly opt-in
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior.registry import BehaviorRegistry
from app.behavior.slots import SlotService
from app.core.config import Settings
from app.core.exceptions import NotFoundError, ValidationError
from app.governance.audit import AuditService
from app.models import AgentVersion, AuditLog, SreAction
from app.models.sre import SreIncident

_SLOT_ACTIONS = {"rollback_behavior", "shift_traffic"}
_K8S_ACTIONS = {"restart_pod", "scale_replicas", "disable_feature_flag"}


@dataclass
class ActionPlan:
    action: str
    target: str | None
    blast_radius: str = "single_service"
    rollback_point: bool = False
    available: bool = True
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionResult:
    action_id: str | None
    action: str
    target: str | None
    level: str
    executed: bool
    dry_run: bool
    reversible: bool
    result: str
    decision: dict[str, Any]
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "action": self.action,
            "target": self.target,
            "level": self.level,
            "executed": self.executed,
            "dry_run": self.dry_run,
            "reversible": self.reversible,
            "result": self.result,
            "decision": self.decision,
            "detail": self.detail,
        }


class ActionRunner:
    """Plan, authorize, execute and undo SRE actions for one tenant session."""

    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._audit = AuditService(session)
        self._slots = SlotService(session)
        self._registry = BehaviorRegistry(session)

    # ------------------------------------------------------------------ planning

    async def plan(
        self,
        incident: SreIncident,
        *,
        action: str,
        target: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> ActionPlan:
        params = params or {}
        if action in _SLOT_ACTIONS:
            return await self._plan_slot_action(
                incident, action=action, target=target, params=params
            )
        if action in _K8S_ACTIONS:
            return self._plan_k8s_action(action=action, target=target, params=params)
        return ActionPlan(action=action, target=target, rollback_point=False)

    async def _plan_slot_action(
        self,
        incident: SreIncident,
        *,
        action: str,
        target: str | None,
        params: dict[str, Any],
    ) -> ActionPlan:
        raw_agent = params.get("agent_id") or incident.agent_id or target
        try:
            agent_id = uuid.UUID(str(raw_agent)) if raw_agent else None
        except ValueError as exc:
            raise ValidationError("agent_id must be a UUID", code="invalid_agent_id") from exc
        if agent_id is None:
            raise ValidationError(
                "rollback/shift requires an agent_id on the incident or in params",
                code="agent_required",
            )
        await self._registry.get_agent(agent_id)
        env = str(params.get("env") or "local")
        versions = await self._registry.list_versions(agent_id)
        current = await self._registry.production_version(agent_id)
        slots_before = [
            {"version_id": str(row.version_id), "traffic_pct": row.traffic_pct}
            for row in await self._slots.list(agent_id, env=env)
        ]

        explicit = params.get("version_id")
        to_version: AgentVersion | None = None
        if explicit:
            to_version = await self._registry.get_version(uuid.UUID(str(explicit)))
            if to_version.agent_id != agent_id:
                raise ValidationError(
                    "version does not belong to this agent", code="version_agent_mismatch"
                )
        else:
            to_version = await self._previous_version(agent_id, current, versions)

        return ActionPlan(
            action=action,
            target=target or f"agent:{agent_id}",
            blast_radius=str(params.get("blast_radius") or "single_service"),
            rollback_point=to_version is not None,
            available=True,
            detail={
                "agent_id": str(agent_id),
                "env": env,
                "from_version_id": str(current.id) if current else None,
                "to_version_id": str(to_version.id) if to_version else None,
                "to_artifact_hash": to_version.artifact_hash if to_version else None,
                "traffic_pct": int(params.get("traffic_pct") or 100),
                "slots_before": slots_before,
            },
        )

    async def _previous_version(
        self,
        agent_id: uuid.UUID,
        current: AgentVersion | None,
        versions: list[AgentVersion],
    ) -> AgentVersion | None:
        if current is None:
            return None
        older = [
            row for row in versions if row.id != current.id and row.created_at <= current.created_at
        ]
        if older:
            return older[0]
        return next((row for row in versions if row.id != current.id), None)

    def _plan_k8s_action(
        self, *, action: str, target: str | None, params: dict[str, Any]
    ) -> ActionPlan:
        available = self._settings.sre__kubernetes_enabled and shutil.which("kubectl") is not None
        # restart_pod and scale_replicas are trivially reversible; disabling a flag needs
        # the caller to supply the previous state.
        rollback_point = bool(params.get("rollback_point", action != "disable_feature_flag"))
        return ActionPlan(
            action=action,
            target=target,
            blast_radius=str(params.get("blast_radius") or "single_service"),
            rollback_point=rollback_point,
            available=available,
            detail={
                "namespace": str(params.get("namespace") or "default"),
                "replicas": params.get("replicas"),
                "flag": params.get("flag"),
                "previous_replicas": params.get("previous_replicas"),
                "previous_state": params.get("previous_state"),
            },
        )

    async def daily_quota_used(self) -> int:
        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = (
            (
                await self._session.execute(
                    select(SreAction).where(
                        SreAction.created_at >= day_start,
                        SreAction.result == "success",
                        SreAction.dry_run.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        return len(rows)

    # ----------------------------------------------------------------- execution

    async def run(
        self,
        incident: SreIncident,
        *,
        action: str,
        target: str | None = None,
        params: dict[str, Any] | None = None,
        dry_run: bool = False,
        approver: Any,
        actor_id: uuid.UUID | None = None,
    ) -> ActionResult:
        plan = await self.plan(incident, action=action, target=target, params=params)
        decision = approver.evaluate(
            action=action,
            target=plan.target,
            blast_radius=plan.blast_radius,
            rollback_point=plan.rollback_point,
            daily_quota_used=await self.daily_quota_used(),
            daily_quota=self._settings.sre__daily_action_quota,
        )
        if inspect.isawaitable(decision):
            decision = await decision
        await self._audit.record(
            action="sre.action.decided",
            object_type="sre_incident",
            object_id=str(incident.id),
            actor_id=actor_id,
            detail={"action": action, "decision": decision.to_dict(), "plan": plan.detail},
        )

        if not decision.allow:
            row = await self._record(
                incident,
                action=action,
                target=plan.target,
                level=decision.level,
                result="denied",
                dry_run=dry_run,
                reversible=False,
                audit_id=None,
            )
            audit = await self._audit.record(
                action="sre.action.denied",
                object_type="sre_action",
                object_id=str(row.id),
                actor_id=actor_id,
                detail={
                    "incident_id": str(incident.id),
                    "action": action,
                    "level": decision.level,
                    "ticket": decision.ticket,
                    "rule": decision.rule,
                    "reason": decision.reason,
                },
            )
            row.audit_id = audit.id
            return ActionResult(
                action_id=str(row.id),
                action=action,
                target=plan.target,
                level=decision.level,
                executed=False,
                dry_run=dry_run,
                reversible=False,
                result="denied",
                decision=decision.to_dict(),
                detail={
                    "rule": decision.rule,
                    "reason": decision.reason,
                    "ticket": decision.ticket,
                },
            )

        if decision.level in {"L0", "L1"}:
            result = "observed" if decision.level == "L0" else "suggested"
            row = await self._record(
                incident,
                action=action,
                target=plan.target,
                level=decision.level,
                result=result,
                dry_run=True,
                reversible=False,
                audit_id=None,
            )
            audit = await self._audit.record(
                action=f"sre.action.{result}",
                object_type="sre_action",
                object_id=str(row.id),
                actor_id=actor_id,
                detail={"incident_id": str(incident.id), "action": action, "plan": plan.detail},
            )
            row.audit_id = audit.id
            return ActionResult(
                action_id=str(row.id),
                action=action,
                target=plan.target,
                level=decision.level,
                executed=False,
                dry_run=True,
                reversible=False,
                result=result,
                decision=decision.to_dict(),
                detail=(
                    {"runbook": "docs/runbook.md", "plan": plan.detail}
                    if decision.level == "L1"
                    else {"plan": plan.detail}
                ),
            )

        # ---------------------------------------------------------------- L2 (allowed)
        if dry_run:
            row = await self._record(
                incident,
                action=action,
                target=plan.target,
                level=decision.level,
                result="planned",
                dry_run=True,
                reversible=True,
                audit_id=None,
            )
            audit = await self._audit.record(
                action="sre.action.dry_run",
                object_type="sre_action",
                object_id=str(row.id),
                actor_id=actor_id,
                detail={"incident_id": str(incident.id), "action": action, "plan": plan.detail},
            )
            row.audit_id = audit.id
            return ActionResult(
                action_id=str(row.id),
                action=action,
                target=plan.target,
                level=decision.level,
                executed=False,
                dry_run=True,
                reversible=True,
                result="planned",
                decision=decision.to_dict(),
                detail=plan.detail,
            )

        if not self._settings.sre__auto_remediate:
            row = await self._record(
                incident,
                action=action,
                target=plan.target,
                level=decision.level,
                result="awaiting_approval",
                dry_run=False,
                reversible=True,
                audit_id=None,
            )
            audit = await self._audit.record(
                action="sre.action.awaiting_approval",
                object_type="sre_action",
                object_id=str(row.id),
                actor_id=actor_id,
                detail={"incident_id": str(incident.id), "action": action, "plan": plan.detail},
            )
            row.audit_id = audit.id
            return ActionResult(
                action_id=str(row.id),
                action=action,
                target=plan.target,
                level=decision.level,
                executed=False,
                dry_run=False,
                reversible=True,
                result="awaiting_approval",
                decision=decision.to_dict(),
                detail=plan.detail,
            )

        executed, detail = await self._apply(plan)
        result = "success" if executed else detail.get("status", "ticket_required")
        row = await self._record(
            incident,
            action=action,
            target=plan.target,
            level=decision.level,
            result=result,
            dry_run=False,
            reversible=executed,
            audit_id=None,
        )
        audit = await self._audit.record(
            action="sre.action.execute" if executed else "sre.action.ticket_required",
            object_type="sre_action",
            object_id=str(row.id),
            actor_id=actor_id,
            detail={
                "incident_id": str(incident.id),
                "action": action,
                "plan": plan.detail,
                "result": detail,
            },
        )
        row.audit_id = audit.id
        return ActionResult(
            action_id=str(row.id),
            action=action,
            target=plan.target,
            level=decision.level,
            executed=executed,
            dry_run=False,
            reversible=executed,
            result=result,
            decision=decision.to_dict(),
            detail={**plan.detail, **detail},
        )

    async def _apply(self, plan: ActionPlan) -> tuple[bool, dict[str, Any]]:
        if plan.action in _SLOT_ACTIONS:
            if not plan.available:
                return False, {"status": "ticket_required", "reason": "action unavailable"}
            agent_id = uuid.UUID(str(plan.detail["agent_id"]))
            to_version = plan.detail.get("to_version_id")
            if not to_version:
                return False, {"status": "ticket_required", "reason": "no rollback target"}
            env = str(plan.detail.get("env") or "local")
            if plan.action == "rollback_behavior":
                version, slots = await self._slots.rollback(
                    agent_id, uuid.UUID(str(to_version)), env=env
                )
                return True, {
                    "status": "success",
                    "version_id": str(version.id),
                    "artifact_hash": version.artifact_hash,
                    "slots": [
                        {"version_id": str(row.version_id), "traffic_pct": row.traffic_pct}
                        for row in slots
                    ],
                }
            pct = int(plan.detail.get("traffic_pct") or 100)
            rows = await self._slots.set_slots(
                agent_id, [(uuid.UUID(str(to_version)), pct)], env=env
            )
            return True, {
                "status": "success",
                "slots": [
                    {"version_id": str(row.version_id), "traffic_pct": row.traffic_pct}
                    for row in rows
                ],
            }

        if plan.action in _K8S_ACTIONS:
            if not plan.available:
                return False, {
                    "status": "ticket_required",
                    "reason": "kubernetes executor is not configured (sre__kubernetes_enabled)",
                }
            return self._run_kubectl(plan)

        return False, {"status": "ticket_required", "reason": "unsupported action"}

    def _run_kubectl(self, plan: ActionPlan) -> tuple[bool, dict[str, Any]]:
        namespace = str(plan.detail.get("namespace") or "default")
        target = plan.target or ""
        if not target:
            return False, {"status": "ticket_required", "reason": "target is required"}
        if plan.action == "restart_pod":
            cmd = ["kubectl", "rollout", "restart", f"deployment/{target}", "-n", namespace]
        elif plan.action == "scale_replicas":
            replicas = plan.detail.get("replicas")
            if replicas is None:
                return False, {"status": "ticket_required", "reason": "replicas is required"}
            cmd = [
                "kubectl",
                "scale",
                f"deployment/{target}",
                f"--replicas={int(replicas)}",
                "-n",
                namespace,
            ]
        else:  # disable_feature_flag is executed by flipping a ConfigMap key when present
            flag = plan.detail.get("flag")
            if not flag:
                return False, {"status": "ticket_required", "reason": "flag is required"}
            cmd = [
                "kubectl",
                "patch",
                "configmap",
                f"{target}-flags",
                "-n",
                namespace,
                "--type",
                "merge",
                "-p",
                f'{{"data":{{"{flag}":"off"}}}}',
            ]
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                cmd,
                capture_output=True,
                text=True,
                timeout=self._settings.sre__kubectl_timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, {"status": "failed", "error": str(exc)}
        output = (completed.stdout or completed.stderr or "").strip()[:2000]
        return completed.returncode == 0, {
            "status": "success" if completed.returncode == 0 else "failed",
            "output": output,
        }

    async def _record(
        self,
        incident: SreIncident,
        *,
        action: str,
        target: str | None,
        level: str,
        result: str,
        dry_run: bool,
        reversible: bool,
        audit_id: uuid.UUID | None,
    ) -> SreAction:
        row = SreAction(
            tenant_id=incident.tenant_id,
            alert_id=incident.alert_id,
            level=level,
            action=action,
            target=target,
            result=result,
            dry_run=dry_run,
            reversible=reversible,
            audit_id=audit_id,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    # ---------------------------------------------------------------------- undo

    async def undo(
        self, action_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
    ) -> ActionResult:
        row = await self._session.get(SreAction, action_id)
        if row is None:
            raise NotFoundError(f"sre action {action_id} not found", code="sre_action_not_found")
        if row.dry_run or row.result != "success" or not row.reversible:
            raise ValidationError(
                "only executed reversible actions can be undone", code="action_not_undoable"
            )
        audit = await self._session.get(AuditLog, row.audit_id) if row.audit_id else None
        detail = (audit.detail_json or {}) if audit is not None else {}
        plan = detail.get("plan") or {}
        executed_detail = detail.get("result") or {}

        if row.action in _SLOT_ACTIONS:
            agent_id = uuid.UUID(str(plan.get("agent_id")))
            env = str(plan.get("env") or "local")
            from_version = plan.get("from_version_id")
            if not from_version:
                raise ValidationError("no rollback point recorded", code="no_rollback_point")
            if row.action == "shift_traffic" and plan.get("slots_before") is not None:
                entries = [
                    (uuid.UUID(item["version_id"]), int(item["traffic_pct"]))
                    for item in plan["slots_before"]
                ]
                await self._slots.set_slots(agent_id, entries, env=env)
                restored = entries
            else:
                version, slots = await self._slots.rollback(
                    agent_id, uuid.UUID(str(from_version)), env=env
                )
                restored = [(slot.version_id, slot.traffic_pct) for slot in slots]
                executed_detail = {"restored_version_id": str(version.id)}
            undone_detail = {
                "restored_slots": [
                    {"version_id": str(vid), "traffic_pct": pct} for vid, pct in restored
                ],
                **executed_detail,
            }
        elif row.action in _K8S_ACTIONS and self._settings.sre__kubernetes_enabled:
            ok, undone_detail = self._undo_kubectl(row.action, plan, row.target)
            if not ok:
                raise ValidationError(
                    f"kubernetes undo failed: {undone_detail}", code="undo_failed"
                )
        else:
            raise ValidationError(
                "this action has no automatic undo path", code="action_not_undoable"
            )

        undo_row = SreAction(
            tenant_id=row.tenant_id,
            alert_id=row.alert_id,
            level=row.level,
            action=f"undo:{row.action}",
            target=row.target,
            result="success",
            dry_run=False,
            reversible=False,
        )
        self._session.add(undo_row)
        await self._session.flush()
        audit_row = await self._audit.record(
            action="sre.action.undo",
            object_type="sre_action",
            object_id=str(undo_row.id),
            actor_id=actor_id,
            detail={
                "original_action_id": str(row.id),
                "incident_id": detail.get("incident_id"),
                "result": undone_detail,
            },
        )
        undo_row.audit_id = audit_row.id
        return ActionResult(
            action_id=str(undo_row.id),
            action=undo_row.action,
            target=undo_row.target,
            level=row.level,
            executed=True,
            dry_run=False,
            reversible=False,
            result="success",
            decision={
                "level": row.level,
                "allow": True,
                "execute": True,
                "ticket": False,
                "rule": "manual_undo",
                "reason": "operator undo",
                "source": "builtin",
            },
            detail=undone_detail,
        )

    def _undo_kubectl(
        self, action: str, plan: dict[str, Any], target: str | None
    ) -> tuple[bool, dict[str, Any]]:
        namespace = str(plan.get("namespace") or "default")
        target = target or str(plan.get("target") or "")
        if action == "scale_replicas":
            previous = plan.get("previous_replicas")
            if previous is None:
                return False, {"status": "failed", "error": "previous_replicas missing"}
            cmd = [
                "kubectl",
                "scale",
                f"deployment/{target}",
                f"--replicas={int(previous)}",
                "-n",
                namespace,
            ]
        elif action == "restart_pod":
            cmd = ["kubectl", "rollout", "undo", f"deployment/{target}", "-n", namespace]
        else:
            flag = plan.get("flag")
            previous = plan.get("previous_state", "on")
            if not flag:
                return False, {"status": "failed", "error": "flag missing"}
            cmd = [
                "kubectl",
                "patch",
                "configmap",
                f"{target}-flags",
                "-n",
                namespace,
                "--type",
                "merge",
                "-p",
                f'{{"data":{{"{flag}":"{previous}"}}}}',
            ]
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                cmd,
                capture_output=True,
                text=True,
                timeout=self._settings.sre__kubectl_timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, {"status": "failed", "error": str(exc)}
        return completed.returncode == 0, {
            "status": "success" if completed.returncode == 0 else "failed",
            "output": (completed.stdout or completed.stderr or "").strip()[:2000],
        }
