"""M6 evaluation tests: runner metrics, three-tier gates, judge calibration, and the HTTP surface.

The DB-backed tests bind the app to a throwaway in-memory SQLite engine (same pattern as
``test_auth``) and redirect eval artifact storage to a per-test tmp dir so golden-set files,
the online queue and calibrations never pollute the repository.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from app.core.config import get_settings
from app.core.context import request_id_var, tenant_id_var, user_id_var
from app.core.database import get_session
from app.evals.gate import evaluate_gates
from app.evals.judge import calibrate, cohens_kappa, parse_verdict
from app.evals.online import OnlineEvalStore, OnlineSample, new_sample
from app.evals.runner import FunctionTarget, run_evaluation
from app.evals.service import EvalService, save_calibration
from app.evals.targets import LocalCorpusTarget, lexical_score
from app.evals.types import CaseOutcome, EvalCase
from app.governance.security import hash_password
from app.main import create_app
from app.models import Base, Tenant, User
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

OWNER_EMAIL = "owner@example.com"
VIEWER_EMAIL = "viewer@example.com"
PASSWORD = "s3cret-pw"


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _reset_context() -> AsyncIterator[None]:
    yield
    request_id_var.set("")
    tenant_id_var.set("")
    user_id_var.set("")


@pytest.fixture(autouse=True)
def _isolated_eval_storage(tmp_path, monkeypatch) -> None:
    """Keep golden-set / queue / calibration files inside the test tmp dir."""
    monkeypatch.setattr(get_settings(), "evals__storage_dir", str(tmp_path))


@pytest.fixture()
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture()
async def seeded(session_factory) -> dict[str, uuid.UUID]:
    tenant_id = uuid.uuid4()
    async with session_factory() as s:
        s.add(Tenant(id=tenant_id, name="eval-test"))
        await s.flush()
        s.add_all(
            [
                User(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    email=OWNER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="owner",
                ),
                User(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    email=VIEWER_EMAIL,
                    password_hash=hash_password(PASSWORD),
                    role="viewer",
                ),
            ]
        )
        await s.commit()
    return {"tenant_id": tenant_id}


@pytest.fixture()
async def api(session_factory, monkeypatch) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _override_get_session() -> AsyncIterator:
        async with session_factory() as s:
            try:
                yield s
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override_get_session
    monkeypatch.setattr("app.core.database.get_session_factory", lambda: session_factory)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _login(api: httpx.AsyncClient, email: str) -> str:
    res = await api.post(
        "/api/v1/auth/login",
        json={"email": email, "password": PASSWORD, "tenant": "eval-test"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ----------------------------------------------------------------- unit: metrics


def test_lexical_score_counts_token_overlap() -> None:
    assert lexical_score("cat dog", "the cat sat on the mat") == 1.0
    assert lexical_score("cat dog", "the cat and the dog") == 2.0
    assert lexical_score("cat", "dog bird") == 0.0


def test_parse_verdict_valid_and_malformed() -> None:
    verdict = parse_verdict(
        '{"score": 0.9, "label": "pass", "faithful": true, "rationale": "good"}'
    )
    assert verdict.score == 0.9
    assert verdict.passed
    assert verdict.faithful is True

    bad = parse_verdict("the answer is clearly correct")
    assert bad.score == 0.0
    assert not bad.passed
    assert bad.label == "fail"


def test_cohens_kappa_perfect_agreement() -> None:
    assert cohens_kappa(["pass", "fail", "pass"], ["pass", "fail", "pass"]) == 1.0
    assert cohens_kappa([], []) == 0.0


def test_calibrate_passes_above_threshold() -> None:
    result = calibrate(["pass", "pass", "fail", "fail"], ["pass", "pass", "fail", "fail"])
    assert result.kappa == 1.0
    assert result.passed
    assert result.agreement == 1.0


# ------------------------------------------------------------------- unit: gates


def test_gate_b_blocks_below_floor() -> None:
    outcome = evaluate_gates(
        metrics={"correctness": 0.4},
        per_case=[{"generation": {"correctness": 0.4}}],
        gates={"absolute": {"correctness": 0.8}},
    )
    assert not outcome.passed
    blocked = [r for r in outcome.results if r.gate == "B" and not r.passed]
    assert blocked
    assert "BLOCK" in blocked[0].message


def test_gate_b_passes_above_floor() -> None:
    outcome = evaluate_gates(
        metrics={"correctness": 0.9},
        per_case=[],
        gates={"absolute": {"correctness": 0.8}},
    )
    assert outcome.passed


def test_gate_a_skips_when_sample_too_small() -> None:
    per_case = [{"generation": {"correctness": 0.5}} for _ in range(3)]
    outcome = evaluate_gates(
        metrics={"correctness": 0.5},
        per_case=per_case,
        gates={"regression": {"correctness": 0.05}},
        baseline={"correctness": 0.9},
    )
    a_results = [r for r in outcome.results if r.gate == "A"]
    assert a_results
    # Small n -> the statistical test is skipped and reported as passed (Gate B still applies).
    assert all(r.passed for r in a_results)
    assert any("not meaningful" in r.message for r in a_results)


def test_gate_c_cost_budget() -> None:
    outcome = evaluate_gates(
        metrics={"avg_cost": 0.5},
        per_case=[{"e2e": {"cost": 0.5}}],
        gates={"cost": {"avg_cost": 0.1}},
    )
    assert not outcome.passed


# -------------------------------------------------------------- unit: runner/target


async def test_runner_local_corpus_target_ranks_by_overlap() -> None:
    cases = [
        EvalCase(
            question="vacation leave policy",
            expected="15 days",
            relevant_doc_ids=["doc1"],
            metadata={
                "contexts": [
                    {
                        "doc_id": "doc1",
                        "text": "vacation leave policy grants 15 days",
                        "answer": "15 days",
                    },
                    {"doc_id": "doc2", "text": "the office cat is named pixel"},
                ]
            },
        )
    ]
    result = await run_evaluation(cases, LocalCorpusTarget(top_k=5), dataset_name="leave")
    assert result.sample_size == 1
    assert result.metrics["recall_at_5"] == 1.0
    assert result.metrics["hit_rate"] == 1.0
    assert result.cases[0].actual == "15 days"
    assert result.cases[0].failure_type is None


# ----------------------------------------------------------------- HTTP: datasets


async def test_unauthenticated_dataset_list_rejected(api) -> None:
    res = await api.get("/api/v1/evals/datasets")
    assert res.status_code == 401


async def test_create_and_list_dataset(api, seeded) -> None:
    token = await _login(api, OWNER_EMAIL)
    res = await api.post(
        "/api/v1/evals/datasets",
        headers=_auth(token),
        json={"name": "leave-policy", "cases": [{"question": "how many days?", "expected": "15"}]},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "leave-policy"
    assert body["item_count"] == 1

    listed = await api.get("/api/v1/evals/datasets", headers=_auth(token))
    assert listed.status_code == 200
    assert any(d["name"] == "leave-policy" for d in listed.json()["items"])


async def test_create_dataset_from_jsonl(api, seeded) -> None:
    token = await _login(api, OWNER_EMAIL)
    data = '{"question":"q1","expected":"e1"}\n{"question":"q2","expected":"e2"}'
    res = await api.post(
        "/api/v1/evals/datasets",
        headers=_auth(token),
        json={"name": "jsonl-set", "data": data, "format": "jsonl"},
    )
    assert res.status_code == 200
    assert res.json()["item_count"] == 2


async def test_viewer_forbidden_to_create_dataset(api, seeded) -> None:
    token = await _login(api, VIEWER_EMAIL)
    res = await api.post(
        "/api/v1/evals/datasets",
        headers=_auth(token),
        json={"name": "x", "cases": [{"question": "q"}]},
    )
    assert res.status_code == 403


# ---------------------------------------------------------------------- HTTP: runs


async def _good_bad_outcome(case: EvalCase) -> CaseOutcome:
    if case.question == "good":
        return CaseOutcome(
            question="good",
            answer="right answer",
            cited_doc_ids=["d1"],
            retrieved_doc_ids=["d1"],
            turns=1,
            trace_id="t-good",
        )
    return CaseOutcome(
        question="bad",
        answer="",
        refused=True,
        retrieved_doc_ids=[],
        trace_id="t-bad",
    )


async def test_run_execution_persists_metrics_and_bad_cases(session_factory, seeded, api) -> None:
    settings = get_settings()
    tenant_id_var.set(str(seeded["tenant_id"]))

    async with session_factory() as session:
        service = EvalService(session, settings=settings)
        cases = [
            EvalCase(question="good", expected="right answer", relevant_doc_ids=["d1"]),
            EvalCase(question="bad", expected="right answer", relevant_doc_ids=["d1"]),
        ]
        dataset = await service.create_dataset(name="run-eval", cases=cases)
        run = await service.create_run(dataset_id=dataset.id)
        await session.commit()

        await service.execute_run(run.id, target=FunctionTarget(fn=_good_bad_outcome))
        await session.commit()

        run_row = await service.get_run(run.id)
        assert run_row.status == "completed"
        assert run_row.metrics_json["metrics"]["correctness"] == 0.5

        items, total = await service.bad_cases(run.id)
        assert total == 1
        assert items[0].question == "bad"

    token = await _login(api, OWNER_EMAIL)
    run_res = await api.get(f"/api/v1/evals/runs/{run.id}", headers=_auth(token))
    assert run_res.status_code == 200
    assert run_res.json()["status"] == "completed"

    bad_res = await api.get(f"/api/v1/evals/runs/{run.id}/bad-cases", headers=_auth(token))
    assert bad_res.status_code == 200
    payload = bad_res.json()
    assert payload["total"] == 1
    assert payload["items"][0]["question"] == "bad"


async def test_create_run_via_http_returns_pending(api, seeded, monkeypatch) -> None:
    """The HTTP handler creates the run row; the background executor is stubbed out."""
    monkeypatch.setattr("app.api.v1.evals._run_in_background", _noop_background)
    token = await _login(api, OWNER_EMAIL)
    ds = await api.post(
        "/api/v1/evals/datasets",
        headers=_auth(token),
        json={"name": "http-run", "cases": [{"question": "q", "expected": "e"}]},
    )
    res = await api.post(
        "/api/v1/evals/runs",
        headers=_auth(token),
        json={"dataset_id": ds.json()["id"], "config": {"top_k": 5}},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "pending"
    assert res.json()["config"] == {"top_k": 5}


async def _noop_background(*_args, **_kwargs) -> None:
    return None


# --------------------------------------------------------------- HTTP: online queue


async def test_online_queue_and_promote_to_golden(api, seeded) -> None:
    settings = get_settings()
    tenant = seeded["tenant_id"]
    store = OnlineEvalStore(settings, tenant)
    sample: OnlineSample = store.enqueue(
        new_sample(question="live question", answer="live answer", trace_id="live-trace")
    )

    token = await _login(api, OWNER_EMAIL)
    queue = await api.get("/api/v1/evals/online/queue", headers=_auth(token))
    assert queue.status_code == 200
    items = queue.json()["items"]
    assert any(s["id"] == sample.id for s in items)

    ds = await api.post(
        "/api/v1/evals/datasets",
        headers=_auth(token),
        json={"name": "golden", "cases": []},
    )
    promote = await api.post(
        f"/api/v1/evals/online/{sample.id}/promote",
        headers=_auth(token),
        json={"dataset_id": ds.json()["id"], "expected": "curated answer"},
    )
    assert promote.status_code == 200
    assert promote.json()["item_count"] == 1


# ------------------------------------------------------- HTTP: judge calibration


async def test_calibration_endpoint_404_then_200(api, seeded) -> None:
    settings = get_settings()
    tenant = seeded["tenant_id"]
    token = await _login(api, OWNER_EMAIL)

    missing = await api.get("/api/v1/evals/judge/calibration", headers=_auth(token))
    assert missing.status_code == 404

    result = calibrate(["pass", "fail", "pass"], ["pass", "fail", "pass"])
    save_calibration(
        settings, tenant_id=tenant, judge_version="judge-v1", result=result, labels_source="unit"
    )

    present = await api.get("/api/v1/evals/judge/calibration", headers=_auth(token))
    assert present.status_code == 200
    body = present.json()
    assert body["kappa"] == 1.0
    assert body["passed"] is True
    assert body["n"] == 3


# ------------------------------------------------------- online sampling (M6.6/M7)


def test_online_sampling_enqueues_interaction(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.api.v1.sessions import _maybe_sample_online
    from app.core.context import tenant_id_var
    from app.evals.online import OnlineEvalStore

    settings = get_settings()
    monkeypatch.setattr(settings, "online_eval__enabled", True)
    monkeypatch.setattr(settings, "online_eval__sample_ratio", 1.0)
    monkeypatch.setattr(settings, "evals__storage_dir", str(tmp_path))
    tenant_id_var.set("tenant-online")
    try:
        record = SimpleNamespace(id=uuid.uuid4())
        _maybe_sample_online(settings, record, "what is the sky?", {"final": "blue"}, "t-1")
        samples = OnlineEvalStore(settings, "tenant-online").list()
    finally:
        tenant_id_var.set("")

    assert len(samples) == 1
    assert samples[0].question == "what is the sky?"
    assert samples[0].answer == "blue"
    assert samples[0].trace_id == "t-1"
