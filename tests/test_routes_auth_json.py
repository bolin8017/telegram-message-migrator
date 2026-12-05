"""Tests for the JSON auth routes (app/routes/auth.py).

Uses a minimal FastAPI app with just the auth router to avoid broken imports
in app/main.py (which still references the removed session_manager singleton).
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.routes.auth import limiter, router
from app.telegram_client import SessionManager

from .conftest import TEST_API_HASH, TEST_API_ID

# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Reset slowapi in-memory rate limit counters between tests."""
    limiter._storage.reset()
    yield
    limiter._storage.reset()


def _make_app(single_user_mode: bool = True) -> FastAPI:
    """Create a minimal FastAPI app with just the auth router."""
    app = FastAPI()
    app.include_router(router)
    if single_user_mode:
        app.state.session_manager = MagicMock(spec=SessionManager)
    return app


def _make_client(app: FastAPI) -> AsyncClient:
    """Create an httpx async test client."""
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    )


# ── GET /api/auth/status ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auth_status_returns_json(monkeypatch):
    """GET /api/auth/status returns JSON with account_a and account_b fields."""
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    app = _make_app(single_user_mode=True)
    app.state.session_manager.get_user_info = AsyncMock(return_value=None)

    async with _make_client(app) as client:
        resp = await client.get("/api/auth/status")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    data = resp.json()
    assert "account_a" in data
    assert "account_b" in data
    assert data["account_a"] is None
    assert data["account_b"] is None


@pytest.mark.asyncio
async def test_auth_status_with_authorized_account(monkeypatch):
    """GET /api/auth/status returns AccountInfo for authorized accounts."""
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    app = _make_app(single_user_mode=True)

    async def mock_get_user_info(account):
        if account == "account_a":
            return {"phone": "+1234567890", "name": "Test User", "username": "testuser"}
        return None

    app.state.session_manager.get_user_info = AsyncMock(side_effect=mock_get_user_info)

    async with _make_client(app) as client:
        resp = await client.get("/api/auth/status")

    assert resp.status_code == 200
    data = resp.json()
    assert data["account_a"]["phone"] == "+1234567890"
    assert data["account_a"]["name"] == "Test User"
    assert data["account_b"] is None


# ── POST /api/auth/logout/{account} ──────────────────────────────────


@pytest.mark.asyncio
async def test_logout_returns_json(monkeypatch):
    """POST /api/auth/logout/account_a returns JSON."""
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    app = _make_app(single_user_mode=True)
    app.state.session_manager.is_authorized = AsyncMock(return_value=False)

    async with _make_client(app) as client:
        resp = await client.post("/api/auth/logout/account_a")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    data = resp.json()
    assert data["status"] == "ok"
