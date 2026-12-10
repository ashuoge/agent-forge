"""Orchestration for M12: alert ingestion, triage, action, recovery and postmortems.

The service is the only place that combines the collector, hypothesis generator, OPA
approver and action runner. It is used by the Alertmanager webhook and the operator API,
so both paths share the same safety rails.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.behavior.registry import BehaviorRegistry
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError, ValidationError
from app.governance.audit import AuditService
from app.models import Alert, SreAction
from app.models.sre import INCIDENT_SEVERITIES, SreIncident
from app.sre.action_runner import ActionResult, ActionRunner
from app.sre.approver import build_sre_approver
from app.sre.collector import collect_context, collect_signals
from app.sre.hypothesis import generate_hypotheses
from app.sre.postmortem import draft_postmortem

_SEVERITY_MAP = {
    "p0": "P0",
    "p1": "P1",
    "p2": "P2",
    "p3": "P3",
    "critical": "P0",
    "page": "P1",
    "warning": "P2",
    "ticket": "P2",
    "info": "P3",
}

_OPEN_STATUSES = ("open", "diagnosing", "mitigated")


def severity_from_alert(labels: dict[str, Any]) -> str:
    raw = str(labels.get("severity") or "").strip().lower()
    if raw.upper() in INCIDENT_SEVERITIES:
        return raw.upper()
    return _SEVERITY_MAP.get(raw, "P2")


class SreService:
    """Alert-driven incident lifecycle for one tenant context."""

    def __init__(self, session: AsyncSession, *, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._audit = AuditService(session)
        self._runner = ActionRunner(session, settings=self._settings)
        self._approver = build_sre_approver(self._settings)

    # ------------------------------------------------------------- alert ingestion

    async def handle_alertmanager(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Process an Alertmanager v4 webhook payload."""
        alerts = payload.get("alerts")
        if not isinstance(alerts, list):
            alerts = [payload]
        results: list[dict[str, Any]] = []
        for item in alerts:
            status = str(item.get("status") or payload.get("status") or "firing").lower()
            labels = item.get("labels") or {}
            annotations = item.get("annotations") or {}
            rule = str(labels.get("alertname") or item.get("rule") or "unknown")
            fingerprint = str(item.get("fingerprint") or f"{rule}:{labels}")
            if status == "resolved":
                results.append(await self._resolve(rule, fingerprint))
            else:
                results.append(await self._ingest(rule, fingerprint, labels, annotations, item))
        return {"processed": len(results), "results": results}

    async def _ingest(
        self,
        rule: str,
        fingerprint: str,
        labels: dict[str, Any],
        annotations: dict[str, Any],
        raw: dict[str, Any],
    ) -> dict[str, Any]:
        severity = severity_from_alert(labels)
        summary = str(annotations.get("summary") or rule)
        description = str(annotations.get("description") or "")
        service = labels.get("service") or labels.get("slo")
        agent_id = await self._resolve_agent(labels)

        alert = (
            await self._session.execute(
                select(Alert).where(
                    Alert.rule == rule, Alert.status == "firing", Alert.note == fingerprint
                )
            )
        ).scalar_one_or_none()
        if alert is None:
            alert = Alert(
                tenant_id=self._tenant_id(),
                rule=rule,
                severity=severity,
                status="firing",
                note=fingerprint,
            )
            self._session.add(alert)
            await self._session.flush()

        incident = (
            (
                await self._session.execute(
                    select(SreIncident)
                    .where(
                        SreIncident.alert_id == alert.id,
                        SreIncident.status.in_(_OPEN_STATUSES),
                    )
                    .order_by(SreIncident.created_at.desc())
                )
            )
            .scalars()
            .first()
        )
        created = incident is None
        now = datetime.now(UTC)
        if incident is None:
            incident = SreIncident(
                tenant_id=self._tenant_id(),
                alert_id=alert.id,
                rule=rule,
                severity=severity,
                status="open",
                title=summary,
                summary=description or summary,
                service=str(service) if service else None,
                agent_id=agent_id,
                context_json={"alert": raw},
                hypotheses_json=[],
                timeline_json=[],
            )
            self._session.add(incident)
            await self._session.flush()
            self._timeline(incident, "alert.fired", {"rule": rule, "severity": severity})

        await self._audit.record(
            action="sre.alert.fired",
            object_type="sre_incident",
            object_id=str(incident.id),
            detail={"rule": rule, "severity": severity, "fingerprint": fingerprint},
        )
        await self.triage(incident.id, _internal=True)
        await self._maybe_auto_remediate(incident)
        return {
            "status": "firing",
            "incident_id": str(incident.id),
            "severity": incident.severity,
            "created": created,
            "rule": rule,
            "at": now.isoformat(),
        }

    async def _resolve(self, rule: str, fingerprint: str) -> dict[str, Any]:
        alerts = list(
            (
                await self._session.execute(
                    select(Alert).where(Alert.rule == rule, Alert.status == "firing")
                )
            )
            .scalars()
            .all()
        )
        matched = [
            row for row in alerts if fingerprint in (row.note or "") or row.note == fingerprint
        ]
        if not matched and alerts:
            matched = alerts
        resolved: list[str] = []
        now = datetime.now(UTC)
        for alert in matched:
            alert.status = "resolved"
            alert.resolved_at = now
            incidents = list(
                (
                    await self._session.execute(
                        select(SreIncident).where(
                            SreIncident.alert_id == alert.id,
                            SreIncident.status.in_(_OPEN_STATUSES),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for incident in incidents:
                incident.status = "resolved"
                incident.resolved_at = now
                self._timeline(incident, "alert.resolved", {"rule": rule})
                await self.verify_recovery(incident.id, _internal=True)
                resolved.append(str(incident.id))
            await self._audit.record(
                action="sre.alert.resolved",
                object_type="alert",
                object_id=str(alert.id),
                detail={"rule": rule, "incidents": len(incidents)},
            )
        return {"status": "resolved", "rule": rule, "incidents": resolved}

    async def _resolve_agent(self, labels: dict[str, Any]) -> uuid.UUID | None:
        raw = labels.get("agent_id")
        if raw:
            try:
                return uuid.UUID(str(raw))
            except ValueError:
                return None
        name = labels.get("agent")
        if name:
            agent = await BehaviorRegistry(self._session).get_agent_by_name(str(name))
            if agent is not None:
                return agent.id
        return None

    def _tenant_id(self) -> uuid.UUID:
        from app.core.context import current_tenant_id

        raw = current_tenant_id()
        try:
            return uuid.UUID(str(raw))
        except (TypeError, ValueError) as exc:
            raise NotFoundError("no tenant in context", code="tenant_required") from exc

    # ---------------------------------------------------------------- diagnosis

    async def triage(self, incident_id: uuid.UUID, *, _internal: bool = False) -> dict[str, Any]:
        incident = await self._get_incident(incident_id)
        context = await collect_context(self._session, incident=incident, settings=self._settings)
        hypotheses = [
            item.to_dict()
            for item in generate_hypotheses(context.to_dict(), settings=self._settings)
        ]
        incident.context_json = context.to_dict()
        incident.hypotheses_json = hypotheses
        if incident.status == "open":
            incident.status = "diagnosing"
        self._timeline(
            incident,
            "sre.triaged",
            {
                "hypotheses": len(hypotheses),
                "error_rate": context.golden_signals.error_rate,
                "p95_latency_ms": context.golden_signals.p95_latency_ms,
            },
        )
        await self._audit.record(
            action="sre.triage",
            object_type="sre_incident",
            object_id=str(incident.id),
            detail={
                "hypotheses": [item["title"] for item in hypotheses],
                "window_minutes": context.window_minutes,
            },
        )
        await self._session.flush()
        return {
            "incident_id": str(incident.id),
            "hypotheses": hypotheses,
            "golden_signals": context.golden_signals.to_dict(),
            "auto": _internal,
        }

    async def _maybe_auto_remediate(self, incident: SreIncident) -> ActionResult | None:
        """Roll back the previous behaviour version when a recent change is the likely cause."""
        if not self._settings.sre__auto_remediate or incident.agent_id is None:
            return None
        changes = (incident.context_json or {}).get("recent_changes") or []
        if not any(str(item.get("action", "")).startswith("behavior.") for item in changes):
            result = await self._runner.run(
                incident,
                action="suggest_runbook",
                params={},
                dry_run=True,
                approver=self._approver,
            )
            self._timeline(incident, "sre.runbook_suggested", {"action_id": result.action_id})
            return result

        result = await self._runner.run(
            incident,
            action="rollback_behavior",
            params={"agent_id": str(incident.agent_id)},
            dry_run=False,
            approver=self._approver,
        )
        self._timeline(
            incident,
            "sre.auto_remediate",
            {
                "action": result.action,
                "level": result.level,
                "result": result.result,
                "action_id": result.action_id,
            },
        )
        if result.executed:
            await self.verify_recovery(incident.id, _internal=True)
        return result

    # ------------------------------------------------------------------ actions

    async def execute_action(
        self,
        incident_id: uuid.UUID,
        *,
        action: str,
        target: str | None = None,
        params: dict[str, Any] | None = None,
        dry_run: bool = False,
        actor_id: uuid.UUID | None = None,
    ) -> ActionResult:
        incident = await self._get_incident(incident_id)
        result = await self._runner.run(
            incident,
            action=action,
            target=target,
            params=params or {},
            dry_run=dry_run,
            approver=self._approver,
            actor_id=actor_id,
        )
        self._timeline(
            incident,
            "sre.action",
            {
                "action": action,
                "level": result.level,
                "result": result.result,
                "dry_run": result.dry_run,
                "action_id": result.action_id,
            },
        )
        await self._session.flush()
        return result

    async def undo_action(
        self, action_id: uuid.UUID, *, actor_id: uuid.UUID | None = None
    ) -> ActionResult:
        return await self._runner.undo(action_id, actor_id=actor_id)

    # --------------------------------------------------------------- recovery

    async def verify_recovery(
        self, incident_id: uuid.UUID, *, _internal: bool = False
    ) -> dict[str, Any]:
        incident = await self._get_incident(incident_id)
        before = (incident.context_json or {}).get("golden_signals") or {}
        window = max(1, min(15, self._settings.sre__lookback_hours * 60))
        after = await collect_signals(self._session, window_minutes=window)
        thresholds = {
            "error_rate": self._settings.observability__alert_error_rate,
            "p95_latency_ms": self._settings.observability__alert_p95_ms,
        }
        recovered = (
            after.error_rate < thresholds["error_rate"]
            and after.p95_latency_ms < thresholds["p95_latency_ms"]
        )
        context = dict(incident.context_json or {})
        context["recovery"] = {
            "checked_at": datetime.now(UTC).isoformat(),
            "recovered": recovered,
            "before": before,
            "after": after.to_dict(),
            "thresholds": thresholds,
        }
        incident.context_json = context
        if recovered and incident.status in ("open", "diagnosing"):
            incident.status = "mitigated"
        self._timeline(
            incident,
            "sre.recovery_verified",
            {"recovered": recovered, "window_minutes": window},
        )
        await self._audit.record(
            action="sre.recovery.verified",
            object_type="sre_incident",
            object_id=str(incident.id),
            detail={"recovered": recovered, "after": after.to_dict(), "thresholds": thresholds},
        )
        await self._session.flush()
        return {
            "incident_id": str(incident.id),
            "status": incident.status,
            "recovered": recovered,
            "before": before,
            "after": after.to_dict(),
            "thresholds": thresholds,
            "auto": _internal,
        }

    # -------------------------------------------------------------- postmortem

    async def generate_postmortem(self, incident_id: uuid.UUID) -> str:
        incident = await self._get_incident(incident_id)
        actions = await self._actions_for(incident)
        context = incident.context_json or {}
        markdown = draft_postmortem(
            incident,
            context=context,
            hypotheses=list(incident.hypotheses_json or []),
            actions=actions,
            recovery=context.get("recovery"),
        )
        incident.postmortem_md = markdown
        if incident.status != "archived":
            incident.status = "postmortem_draft"
        self._timeline(incident, "sre.postmortem_drafted", {"chars": len(markdown)})
        await self._audit.record(
            action="sre.postmortem.drafted",
            object_type="sre_incident",
            object_id=str(incident.id),
            detail={"actions": len(actions)},
        )
        await self._session.flush()
        await self._session.refresh(incident)
        return markdown

    async def archive_postmortem(self, incident_id: uuid.UUID) -> SreIncident:
        incident = await self._get_incident(incident_id)
        if not incident.postmortem_md:
            raise ValidationError(
                "generate the postmortem draft before archiving", code="postmortem_missing"
            )
        incident.status = "archived"
        incident.resolved_at = incident.resolved_at or datetime.now(UTC)
        self._timeline(incident, "sre.postmortem_archived", None)
        await self._audit.record(
            action="sre.postmortem.archived",
            object_type="sre_incident",
            object_id=str(incident.id),
            detail={"severity": incident.severity},
        )
        await self._session.flush()
        await self._session.refresh(incident)
        return incident

    async def _actions_for(self, incident: SreIncident) -> list[SreAction]:
        stmt = select(SreAction)
        if incident.alert_id is not None:
            stmt = stmt.where(SreAction.alert_id == incident.alert_id)
        else:
            stmt = stmt.where(SreAction.created_at >= incident.created_at)
        rows = (
            (await self._session.execute(stmt.order_by(SreAction.created_at.asc()))).scalars().all()
        )
        return list(rows)

    async def get_incident(self, incident_id: uuid.UUID) -> SreIncident:
        """Load one incident, raising 404 when it does not exist for this tenant."""
        return await self._get_incident(incident_id)

    async def _get_incident(self, incident_id: uuid.UUID) -> SreIncident:
        incident = await self._session.get(SreIncident, incident_id)
        if incident is None:
            raise NotFoundError(f"sre incident {incident_id} not found", code="incident_not_found")
        return incident

    def _timeline(self, incident: SreIncident, event: str, detail: Any = None) -> None:
        entries = list(incident.timeline_json or [])
        entries.append({"at": datetime.now(UTC).isoformat(), "event": event, "detail": detail})
        incident.timeline_json = entries
