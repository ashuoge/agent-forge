"""M12 Agentic SRE tests: levels, OPA fallback, triage, actions, undo and postmortems.

DB-backed tests bind the app to an in-memory SQLite database (same pattern as
``test_observability``). No real Alertmanager, OPA or Kubernetes is required: ``respx``
mocks OPA and the Kubernetes executor is disabled by default, which is itself asserted.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from app.behavior.slots import SlotService
from app.core.config import Settings
from app.core.context import tenant_id_var
from app.core.database import get_session
from app.core.exceptions import ValidationError
from app.governance.security import hash_password
from app.main import create_app
from app.models import (
    Agent,
    AgentVersion,
    AuditLog,
    Base,
    BehaviorSlot,
    LlmCall,
    SreAction,
    SreIncident,
    Tenant,
    ToolInvocation,
    ToolRegistry,
    TraceSpan,
    User,
)
from app.models.base import SKIP_TENANT_FILTER
from app.sre.approver import OpaSreApprover, SreApprover
from app.sre.collector import collect_context
from app.sre.hypothesis import generate_hypotheses
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@sre.io"
PASSWORD = "sre-pass-123"
TENANT_NAME = "sre-test"


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    tenant_id_var.set("")
    yield
    tenant_id_var.set("")


@pytest.fixture()
async def session_factory() -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture()
async def api(session_factory, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _override():
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _seed_tenant(factory, *, name: str = TENANT_NAME) -> uuid.UUID:
    async with factory() as session:
        tenant = Tenant(
            id=uuid.uuid4(),
            name=name,
            plan="pro",
            budget_daily=Decimal("100"),
            budget_monthly=Decimal("1000"),
        )
        session.add(tenant)
        await session.flush()
        session.add(
            User(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                email=OWNER_EMAIL if name == TENANT_NAME else f"owner@{name}.io",
                password_hash=hash_password(PASSWORD),
                role="owner",
                status="active",
            )
        )
        tenant_id_var.set(str(tenant.id))
        await session.commit()
        return tenant.id


async def _login(api: httpx.AsyncClient, tenant: str = TENANT_NAME) -> str:
    email = OWNER_EMAIL if tenant == TENANT_NAME else f"owner@{tenant}.io"
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD, "tenant": tenant},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


async def _seed_incident(
    factory,
    tenant_id: uuid.UUID,
    *,
    agent_id: uuid.UUID | None = None,
    rule: str = "AgentForgeHighErrorRate",
) -> uuid.UUID:
    async with factory() as session:
        tenant_id_var.set(str(tenant_id))
        incident = SreIncident(
            tenant_id=tenant_id,
            rule=rule,
            severity="P1",
            status="diagnosing",
            title="HTTP error rate above 5%",
            summary="5xx share above the threshold",
            agent_id=agent_id,
            context_json={"golden_signals": {"error_rate": 0.2, "p95_latency_ms": 9000}},
            hypotheses_json=[{"rank": 1, "title": "Recent behaviour change", "confidence": 0.8}],
            timeline_json=[],
        )
        session.add(incident)
        await session.commit()
        return incident.id


async def _seed_agent(factory, tenant_id: uuid.UUID) -> dict:
    """Create agent ``support-agent`` with a good v1 (previous) and bad v2 (current)."""
    now = datetime.now(UTC)
    async with factory() as session:
        tenant_id_var.set(str(tenant_id))
        agent = Agent(
            tenant_id=tenant_id,
            name="support-agent",
            spec_json={"graph_template": "react"},
            graph_template="react",
            status="active",
        )
        session.add(agent)
        await session.flush()
        good = AgentVersion(
            tenant_id=tenant_id,
            agent_id=agent.id,
            version="1.0.0",
            artifact_hash="sha256:" + "a" * 64,
            spec_json={"graph_template": "react"},
            prompt_refs_json={},
            status="deprecated",
            created_at=now - timedelta(hours=2),
        )
        bad = AgentVersion(
            tenant_id=tenant_id,
            agent_id=agent.id,
            version="1.1.0",
            artifact_hash="sha256:" + "b" * 64,
            spec_json={"graph_template": "react"},
            prompt_refs_json={},
            status="production",
            created_at=now - timedelta(hours=1),
        )
        session.add_all([good, bad])
        await session.flush()
        session.add(
            BehaviorSlot(
                tenant_id=tenant_id,
                agent_id=agent.id,
                version_id=bad.id,
                traffic_pct=100,
                env="local",
            )
        )
        await session.commit()
        return {
            "agent_id": agent.id,
            "good_version_id": good.id,
            "bad_version_id": bad.id,
        }


# ------------------------------------------------------------------ policy levels


def test_builtin_approver_levels() -> None:
    approver = SreApprover()
    read = approver.evaluate(action="read_trace")
    assert (read.allow, read.level, read.execute) == (True, "L0", True)

    suggest = approver.evaluate(action="suggest_runbook")
    assert (suggest.allow, suggest.level, suggest.execute) == (True, "L1", False)

    allowed = approver.evaluate(
        action="rollback_behavior",
        blast_radius="single_service",
        rollback_point=True,
        daily_quota_used=1,
        daily_quota=5,
    )
    assert (allowed.allow, allowed.level, allowed.execute) == (True, "L2", True)

    too_wide = approver.evaluate(
        action="rollback_behavior",
        blast_radius="multi_service",
        rollback_point=True,
    )
    assert too_wide.allow is False
    assert too_wide.rule == "blast_radius_guard"

    no_point = approver.evaluate(action="scale_replicas", rollback_point=False)
    assert no_point.allow is False
    assert no_point.rule == "rollback_point_required"

    exhausted = approver.evaluate(
        action="restart_pod", rollback_point=True, daily_quota_used=5, daily_quota=5
    )
    assert exhausted.allow is False
    assert exhausted.rule == "daily_quota_exceeded"

    l3 = approver.evaluate(action="update_schema")
    assert (l3.allow, l3.level, l3.execute, l3.ticket) == (False, "L3", False, True)

    unknown = approver.evaluate(action="do_something_else")
    assert unknown.allow is False
    assert unknown.level == "L3"


@respx.mock
async def test_opa_approver_uses_sidecar() -> None:
    respx.post("http://opa.test/v1/data/agentforge/sre/decision").mock(
        return_value=httpx.Response(
            200,
            json={
                "result": {
                    "allow": False,
                    "level": "L3",
                    "execute": False,
                    "ticket": True,
                    "rule": "l3_high_risk",
                    "reason": "forbidden",
                }
            },
        )
    )
    decision = await OpaSreApprover("http://opa.test").evaluate(action="delete_data")
    assert decision.source == "opa"
    assert (decision.allow, decision.level, decision.ticket) == (False, "L3", True)


@respx.mock
async def test_opa_approver_falls_back_when_unreachable() -> None:
    respx.post("http://opa.test/v1/data/agentforge/sre/decision").mock(
        side_effect=httpx.ConnectError("down")
    )
    decision = await OpaSreApprover("http://opa.test").evaluate(
        action="rollback_behavior", rollback_point=True
    )
    assert decision.source == "builtin_fallback"
    assert decision.level == "L2"
    assert decision.allow is True


# ---------------------------------------------------------------------- collector


async def test_collector_and_hypotheses(session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        now = datetime.now(UTC)
        tool = ToolRegistry(
            tenant_id=tenant_id,
            name="http_fetch",
            contract_json={},
            endpoint_type="builtin",
            status="active",
        )
        incident = SreIncident(
            tenant_id=tenant_id,
            rule="AgentForgeToolFailureRate",
            severity="P1",
            status="open",
            title="Tool failure rate above 20%",
            summary="",
            context_json={},
            hypotheses_json=[],
            timeline_json=[],
        )
        session.add_all([tool, incident])
        await session.flush()
        session.add_all(
            [
                TraceSpan(
                    tenant_id=tenant_id,
                    trace_id="t-1",
                    span_id="s-1",
                    name="agent.run",
                    kind="agent",
                    status="error",
                    attributes={"error": "tool timeout", "service": "backend"},
                    duration_ms=7000,
                    started_at=now,
                ),
                LlmCall(
                    tenant_id=tenant_id,
                    alias="balanced",
                    model="qwen2.5-7b",
                    latency_ms=6000,
                    cost=Decimal("0.5"),
                    created_at=now,
                ),
                ToolInvocation(
                    tenant_id=tenant_id,
                    tool_id=tool.id,
                    status="error",
                    latency_ms=9000,
                    error="timeout",
                    created_at=now,
                ),
            ]
        )
        await session.commit()

        context = await collect_context(session, incident=incident, window_minutes=60)
        signals = context.golden_signals
        assert signals.spans_error == 1
        assert signals.error_rate > 0
        assert signals.tool_failure_rate == 1.0
        assert context.top_failing_tools[0]["tool"] == "http_fetch"

        hypotheses = generate_hypotheses(context.to_dict())
        assert 1 <= len(hypotheses) <= 3
        assert "tool" in hypotheses[0].title.lower()


def test_hypotheses_are_capped_at_three() -> None:
    settings = Settings(sre__max_hypotheses=3)
    context = {
        "golden_signals": {
            "error_rate": 0.4,
            "tool_failure_rate": 0.6,
            "p95_latency_ms": 9000,
            "llm_p95_latency_ms": 8000,
            "llm_cost_usd": 1.0,
        },
        "top_failing_tools": [{"tool": "http_fetch", "failures": 12}],
        "recent_changes": [{"action": "behavior.publish", "object_id": "v2", "at": "now"}],
        "error_spans": [{"name": "agent.run"}],
        "slow_spans": [{"name": "agent.run"}],
    }
    hypotheses = generate_hypotheses(context, settings=settings)
    assert len(hypotheses) == 3
    assert [item.rank for item in hypotheses] == [1, 2, 3]


# ----------------------------------------------------------------------- webhook


async def test_alertmanager_webhook_firing_and_resolved(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "AgentForgeHighErrorRate",
                    "severity": "page",
                    "slo": "availability",
                },
                "annotations": {
                    "summary": "HTTP error rate above 5%",
                    "description": "5xx share 12%",
                },
                "fingerprint": "fp-123",
                "startsAt": datetime.now(UTC).isoformat(),
            }
        ],
    }
    res = await api.post("/api/v1/observability/alerts", json=payload)
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["processed"] == 1
    incident_id = body["results"][0]["incident_id"]
    assert body["results"][0]["severity"] == "P1"

    token = await _login(api)
    listing = await api.get("/api/v1/sre/incidents", headers={"Authorization": f"Bearer {token}"})
    assert listing.status_code == 200, listing.text
    assert listing.json()["total"] == 1

    detail = await api.get(
        f"/api/v1/sre/incidents/{incident_id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert data["status"] == "diagnosing"
    assert data["hypotheses"]
    assert any(event["event"] == "alert.fired" for event in data["timeline"])

    resolved = {
        "version": "4",
        "status": "resolved",
        "alerts": [
            {
                "status": "resolved",
                "labels": {"alertname": "AgentForgeHighErrorRate", "severity": "page"},
                "annotations": {},
                "fingerprint": "fp-123",
            }
        ],
    }
    res = await api.post("/api/v1/observability/alerts", json=resolved)
    assert res.status_code == 202, res.text
    after = await api.get(
        f"/api/v1/sre/incidents/{incident_id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert after.json()["status"] == "resolved"

    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        actions = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "sre.alert.fired")))
            .scalars()
            .all()
        )
        assert actions


async def test_webhook_requires_configured_token(api, session_factory, monkeypatch) -> None:
    await _seed_tenant(session_factory)
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sre__webhook_token", "shared")
    payload = {"status": "firing", "alerts": [{"labels": {"alertname": "X"}}]}
    denied = await api.post("/api/v1/observability/alerts", json=payload)
    assert denied.status_code == 403
    allowed = await api.post(
        "/api/v1/observability/alerts",
        json=payload,
        headers={"X-Alertmanager-Token": "shared"},
    )
    assert allowed.status_code == 202, allowed.text


async def test_webhook_tenant_label_resolution(session_factory) -> None:
    from app.api.v1.observability import _resolve_webhook_tenant

    first = await _seed_tenant(session_factory, name="tenant-a")
    second = await _seed_tenant(session_factory, name="tenant-b")
    assert first != second
    async with session_factory() as session:
        resolved = await _resolve_webhook_tenant(
            session,
            {"alerts": [{"labels": {"tenant": "tenant-b"}}]},
            Settings(),
        )
        assert resolved == second
        with pytest.raises(ValidationError):
            await _resolve_webhook_tenant(
                session, {"alerts": [{"labels": {"alertname": "X"}}]}, Settings()
            )


# ----------------------------------------------------------------------- actions


async def test_l3_action_is_denied_and_audited(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    incident_id = await _seed_incident(session_factory, tenant_id)
    token = await _login(api)
    res = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/actions",
        json={"action": "update_schema"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["result"] == "denied"
    assert body["level"] == "L3"
    assert body["executed"] is False
    assert body["decision"]["ticket"] is True

    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        action = (
            await session.execute(select(SreAction).where(SreAction.action == "update_schema"))
        ).scalar_one()
        assert action.result == "denied"
        audits = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "sre.action.denied")))
            .scalars()
            .all()
        )
        assert audits


async def test_l2_dry_run_execute_and_undo(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    agent = await _seed_agent(session_factory, tenant_id)
    incident_id = await _seed_incident(session_factory, tenant_id, agent_id=agent["agent_id"])
    token = await _login(api)
    headers = {"Authorization": f"Bearer {token}"}

    dry = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/actions",
        json={"action": "rollback_behavior", "dry_run": True},
        headers=headers,
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["result"] == "planned"
    assert dry.json()["dry_run"] is True
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        slots = await SlotService(session).list(agent["agent_id"], env="local")
        assert [(row.version_id, row.traffic_pct) for row in slots] == [
            (agent["bad_version_id"], 100)
        ]

    executed = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/actions",
        json={"action": "rollback_behavior"},
        headers=headers,
    )
    assert executed.status_code == 200, executed.text
    result = executed.json()
    assert result["result"] == "success"
    assert result["executed"] is True
    assert result["reversible"] is True
    action_id = result["action_id"]
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        slots = await SlotService(session).list(agent["agent_id"], env="local")
        assert [(row.version_id, row.traffic_pct) for row in slots] == [
            (agent["good_version_id"], 100)
        ]

    undone = await api.post(f"/api/v1/sre/actions/{action_id}/undo", headers=headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()["result"] == "success"
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        slots = await SlotService(session).list(agent["agent_id"], env="local")
        assert [(row.version_id, row.traffic_pct) for row in slots] == [
            (agent["bad_version_id"], 100)
        ]
        undo_audits = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "sre.action.undo")))
            .scalars()
            .all()
        )
        assert undo_audits


async def test_unconfigured_kubernetes_action_becomes_ticket(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    incident_id = await _seed_incident(session_factory, tenant_id)
    token = await _login(api)
    res = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/actions",
        json={"action": "restart_pod", "target": "backend"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["level"] == "L2"
    assert body["executed"] is False
    assert body["result"] == "ticket_required"


# ------------------------------------------------------------------- postmortems


async def test_postmortem_draft_and_archive(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    incident_id = await _seed_incident(session_factory, tenant_id)
    token = await _login(api)
    headers = {"Authorization": f"Bearer {token}"}

    draft = await api.post(f"/api/v1/sre/incidents/{incident_id}/postmortem", headers=headers)
    assert draft.status_code == 200, draft.text
    body = draft.json()
    assert body["status"] == "postmortem_draft"
    assert "Postmortem" in body["markdown"]
    assert "Improvement items" in body["markdown"]
    assert "Timeline" in body["markdown"]

    archived = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/postmortem/archive", headers=headers
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"

    other_id = await _seed_incident(session_factory, tenant_id, rule="OtherRule")
    missing = await api.post(
        f"/api/v1/sre/incidents/{other_id}/postmortem/archive", headers=headers
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "postmortem_missing"


async def test_sre_permissions_are_enforced(api, session_factory) -> None:
    tenant_id = await _seed_tenant(session_factory)
    incident_id = await _seed_incident(session_factory, tenant_id)
    # An owner token is required for write endpoints; a viewer token must be rejected.
    async with session_factory() as session:
        tenant_id_var.set(str(tenant_id))
        user = (
            await session.execute(
                select(User)
                .where(User.email == OWNER_EMAIL)
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).scalar_one()
        user.role = "viewer"
        await session.commit()
    viewer = await _login(api)
    res = await api.post(
        f"/api/v1/sre/incidents/{incident_id}/actions",
        json={"action": "read_trace"},
        headers={"Authorization": f"Bearer {viewer}"},
    )
    assert res.status_code == 403
