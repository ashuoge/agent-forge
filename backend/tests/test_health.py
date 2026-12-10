"""M0 acceptance tests: health endpoints, request id, error envelope, config digest."""

from __future__ import annotations

import httpx
from app.core.config import get_settings, load_yaml_config


async def test_healthz_ok(client: httpx.AsyncClient) -> None:
    res = await client.get("/healthz")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert body["env"]


async def test_request_id_header_and_echo(client: httpx.AsyncClient) -> None:
    res = await client.get("/healthz", headers={"X-Request-ID": "abc123"})
    assert res.headers["X-Request-ID"] == "abc123"


async def test_readyz_reports_failed_dependencies() -> None:
    # No datastores are running in unit tests, so readiness must fail closed (503)
    # and name the offending dependencies rather than returning 500.
    from app.main import create_app

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.get("/readyz")
    assert res.status_code == 503
    body = res.json()
    assert body["status"] == "unavailable"
    assert body["failed_dependencies"]


async def test_unknown_route_uses_error_envelope(client: httpx.AsyncClient) -> None:
    res = await client.get("/api/v1/does-not-exist")
    assert res.status_code == 404
    body = res.json()
    assert set(body) >= {"code", "message", "details", "request_id"}


async def test_config_layering_overrides_base() -> None:
    # local.yaml overrides base.yaml's INFO default for logging.level
    merged = load_yaml_config("local")
    assert merged["logging"]["level"] == "DEBUG"


def test_config_digest_is_deterministic() -> None:
    settings = get_settings()
    assert settings.config_digest == get_settings().config_digest
    assert settings.config_digest.startswith("sha256:")
