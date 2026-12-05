"""Admission to the in-memory registry, and when a session ends.

The registry bounds how many sessions are held in memory. A full registry
makes room by unloading the least recently active idle session (its
database row stays, so it is rebuilt on its next request); only sessions
doing work are never unloaded. A session ends after ``SESSION_EXPIRY_DAYS``
without a request, or after an hour if it never completed a Telegram login.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.middleware import hash_token
from app.routes import auth, transfer
from app.routes import setup as setup_routes
from app.routes.auth import limiter

from .conftest import TEST_SERVER_SECRET


@pytest.fixture(autouse=True)
def no_rate_limit():
    limiter._storage.reset()
    limiter.enabled = False
    yield
    limiter.enabled = True
    limiter._storage.reset()


@pytest.fixture
async def multi_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("MAX_USER_CONTEXTS", "2")

    application = FastAPI()
    for router in (auth, transfer, setup_routes):
        application.include_router(router.router)

    from app.database import init_db

    await init_db()
    application.state.db_path = str(tmp_path / "test.db")
    return application


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="https://test")


async def _setup(application: FastAPI) -> tuple[int, str | None]:
    """Run the credentials step as a new visitor; return (status, cookie)."""
    async with _http(application) as http:
        resp = await http.post("/api/setup/credentials", json={"api_id": 1, "api_hash": "h"})
        return resp.status_code, http.cookies.get("session_id")


async def _rows(application: FastAPI) -> dict[str, dict]:
    async with aiosqlite.connect(application.state.db_path) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM user_sessions")
        return {row["session_token_hash"]: dict(row) for row in await cursor.fetchall()}


async def _set_row(application: FastAPI, token: str, **columns) -> None:
    assignments = ", ".join(f"{name} = ?" for name in columns)
    async with aiosqlite.connect(application.state.db_path) as db:
        await db.execute(
            f"UPDATE user_sessions SET {assignments} WHERE session_token_hash = ?",
            (*columns.values(), hash_token(token)),
        )
        await db.commit()


def _ago(**delta) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


def _mark_busy(token: str) -> None:
    uc.get_context(token).engine = MagicMock(is_running=True)


# ── Admission ─────────────────────────────────────────────────────────


async def test_full_registry_makes_room_by_unloading_the_idlest_session(multi_app):
    _, first = await _setup(multi_app)
    _, second = await _setup(multi_app)
    uc.get_context(first).last_active = _ago(minutes=30)
    uc.get_context(second).last_active = _ago(minutes=5)

    status, third = await _setup(multi_app)

    assert status == 200
    assert uc.get_context(first) is None
    assert uc.get_context(second) is not None
    assert uc.get_context(third) is not None


async def test_unloaded_session_is_disconnected_and_keeps_its_row(multi_app):
    _, first = await _setup(multi_app)
    _, second = await _setup(multi_app)
    victim = uc.get_context(first)
    victim.last_active = _ago(minutes=30)
    victim.session_manager = MagicMock(disconnect_all=AsyncMock())

    await _setup(multi_app)

    victim.session_manager.disconnect_all.assert_awaited_once()
    assert hash_token(first) in await _rows(multi_app)


async def test_unloaded_session_comes_back_on_its_next_request(multi_app):
    _, first = await _setup(multi_app)
    await _setup(multi_app)
    await _setup(multi_app)
    assert uc.get_context(first) is None

    async with _http(multi_app) as http:
        http.cookies.set("session_id", first)
        status = await http.get("/api/auth/status")

    assert status.json()["has_credentials"] is True


async def test_sessions_doing_work_are_never_unloaded(multi_app):
    _, first = await _setup(multi_app)
    _, second = await _setup(multi_app)
    _mark_busy(first)
    _mark_busy(second)

    status, _ = await _setup(multi_app)

    assert status == 503
    assert uc.get_context(first) is not None
    assert uc.get_context(second) is not None


async def test_refused_setup_writes_no_database_row(multi_app):
    _, first = await _setup(multi_app)
    _, second = await _setup(multi_app)
    _mark_busy(first)
    _mark_busy(second)

    await _setup(multi_app)

    assert len(await _rows(multi_app)) == 2


async def test_rebuild_at_capacity_answers_503_not_logged_out(multi_app):
    _, first = await _setup(multi_app)
    _, second = await _setup(multi_app)
    _, third = await _setup(multi_app)  # unloads `first`
    _mark_busy(second)
    _mark_busy(third)

    async with _http(multi_app) as http:
        http.cookies.set("session_id", first)
        resp = await http.get("/api/transfer/status")

    assert resp.status_code == 503


# ── Expiry ────────────────────────────────────────────────────────────


async def test_a_request_keeps_the_session_alive_past_the_expiry_window(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _, token = await _setup(multi_app)
    await _set_row(multi_app, token, encrypted_session_a=b"blob", last_active=_ago(days=8).isoformat())
    async with _http(multi_app) as http:
        http.cookies.set("session_id", token)
        await http.get("/api/auth/status")

    await cleanup_sessions(get_settings())

    rows = await _rows(multi_app)
    assert datetime.fromisoformat(rows[hash_token(token)]["last_active"]) > _ago(minutes=1)


async def test_a_session_without_requests_expires_and_is_shut_down(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _, token = await _setup(multi_app)
    ctx = uc.get_context(token)
    ctx.last_active = _ago(days=8)
    ctx.session_manager = MagicMock(disconnect_all=AsyncMock())
    ctx.live_forwarder = MagicMock(active=True, stop=AsyncMock())
    await _set_row(multi_app, token, encrypted_session_a=b"blob", last_active=_ago(days=8).isoformat())

    await cleanup_sessions(get_settings())

    assert await _rows(multi_app) == {}
    assert uc.get_context(token) is None
    ctx.live_forwarder.stop.assert_awaited_once()
    ctx.session_manager.disconnect_all.assert_awaited_once()


async def test_a_job_outlives_days_without_a_request_inside_the_expiry_window(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _, token = await _setup(multi_app)
    ctx = uc.get_context(token)
    ctx.last_active = _ago(days=2)  # e.g. a job waiting at the daily cap, nobody watching
    ctx.engine = MagicMock(is_running=True)
    await _set_row(multi_app, token, encrypted_session_a=b"blob", last_active=_ago(days=2).isoformat())

    await cleanup_sessions(get_settings())

    assert uc.get_context(token) is ctx
    ctx.engine.stop.assert_not_called()


async def test_a_job_ends_with_its_session_after_the_expiry_window(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _, token = await _setup(multi_app)
    ctx = uc.get_context(token)
    ctx.last_active = _ago(days=8)
    ctx.session_manager = MagicMock(disconnect_all=AsyncMock())
    ctx.engine = MagicMock(is_running=True, stop=AsyncMock())
    await _set_row(multi_app, token, encrypted_session_a=b"blob", last_active=_ago(days=8).isoformat())

    await cleanup_sessions(get_settings())

    assert uc.get_context(token) is None
    ctx.engine.stop.assert_awaited_once()


async def test_a_session_that_never_logged_in_expires_after_an_hour(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _, abandoned = await _setup(multi_app)
    _, logged_in = await _setup(multi_app)
    for token in (abandoned, logged_in):
        uc.get_context(token).last_active = _ago(hours=2)
    await _set_row(multi_app, abandoned, last_active=_ago(hours=2).isoformat())
    await _set_row(multi_app, logged_in, encrypted_session_a=b"blob", last_active=_ago(hours=2).isoformat())

    await cleanup_sessions(get_settings())

    assert set(await _rows(multi_app)) == {hash_token(logged_in)}
    assert uc.get_context(abandoned) is None
    assert uc.get_context(logged_in) is not None


async def test_status_renews_the_session_cookie(multi_app):
    _, token = await _setup(multi_app)

    async with _http(multi_app) as http:
        http.cookies.set("session_id", token)
        resp = await http.get("/api/auth/status")

    renewed = resp.headers.get("set-cookie", "")
    assert f"session_id={token}" in renewed
    assert f"Max-Age={7 * 86400}" in renewed
