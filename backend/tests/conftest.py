"""Shared pytest fixtures."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from app.core.config import get_settings
from app.main import create_app


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture()
def settings():
    return get_settings()


@pytest.fixture()
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """In-process HTTP client bound to the ASGI app (no network/port needed)."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        # ASGITransport does not run lifespan; that is fine for handler-level tests.
        yield ac
