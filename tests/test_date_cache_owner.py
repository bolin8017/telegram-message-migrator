"""The message-date cache belongs to a Telegram account, not to a slot name.

Cached dates are keyed by the Telegram user id of the account that read
them, removed when that account logs out or its owner deletes their data,
and (in multi-user mode) dropped once older than the session lifetime.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.routes import auth, chats
from app.routes import user as user_routes

from .conftest import TEST_SERVER_SECRET

CHAT_ID = 777
MARCH = {"year": 2026, "month": 3}


@pytest.fixture
async def multi_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))

    application = FastAPI()
    for router in (auth, chats, user_routes):
        application.include_router(router.router)

    from app.database import init_db

    await init_db()
    application.state.db_path = str(tmp_path / "test.db")
    return application


def _message(day: int) -> MagicMock:
    msg = MagicMock()
    msg.action = None
    msg.date = datetime(2026, 3, day, 12, tzinfo=UTC)
    return msg


def _session(token: str, telegram_ids: dict[str, int], days: list[int]) -> uc.UserContext:
    """Register a logged-in session whose chats contain messages on *days*."""
    client = MagicMock()

    async def iter_messages(chat, **kwargs):
        for day in sorted(days, reverse=True):
            yield _message(day)

    client.iter_messages = iter_messages
    client.get_input_entity = AsyncMock(side_effect=lambda chat_id: chat_id)
    client.log_out = AsyncMock()

    sm = MagicMock()
    sm.is_authorized = AsyncMock(return_value=True)
    sm.get_client = MagicMock(return_value=client)
    sm.get_account_id = AsyncMock(side_effect=lambda account: telegram_ids.get(account))
    sm.disconnect_all = AsyncMock()
    sm.logout = AsyncMock()
    sm.delete_relay_group = AsyncMock()
    sm.relay_group_id = None

    ctx = uc.UserContext(user_id=telegram_ids["account_a"], session_token=token, session_manager=sm)
    uc.register_context(ctx)
    return ctx


def _http(application: FastAPI, token: str) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="https://test",
        cookies={"session_id": token},
    )


async def _dates(application: FastAPI, token: str) -> list[str]:
    async with _http(application, token) as http:
        resp = await http.get(f"/api/chats/account_a/{CHAT_ID}/message-dates", params=MARCH)
        assert resp.status_code == 200
        return resp.json()["dates"]


async def _cache_owners(application: FastAPI) -> set[str]:
    async with aiosqlite.connect(application.state.db_path) as db:
        cursor = await db.execute("SELECT DISTINCT account FROM chat_date_cache")
        return {row[0] for row in await cursor.fetchall()}


async def test_two_accounts_with_the_same_chat_id_get_their_own_dates(multi_app):
    _session("tok-1", {"account_a": 1001, "account_b": 1002}, days=[14])
    _session("tok-2", {"account_a": 2001, "account_b": 2002}, days=[3, 20])

    first = await _dates(multi_app, "tok-1")
    second = await _dates(multi_app, "tok-2")

    assert first == ["2026-03-14"]
    assert second == ["2026-03-03", "2026-03-20"]


async def test_cache_rows_are_keyed_by_telegram_account_id(multi_app):
    _session("tok-1", {"account_a": 1001, "account_b": 1002}, days=[14])

    await _dates(multi_app, "tok-1")

    assert await _cache_owners(multi_app) == {"1001"}


async def test_deleting_user_data_removes_that_users_cached_dates(multi_app):
    _session("tok-1", {"account_a": 1001, "account_b": 1002}, days=[14])
    _session("tok-2", {"account_a": 2001, "account_b": 2002}, days=[3])
    await _dates(multi_app, "tok-1")
    await _dates(multi_app, "tok-2")

    async with _http(multi_app, "tok-1") as http:
        resp = await http.delete("/api/user/data")

    assert resp.status_code == 200
    assert await _cache_owners(multi_app) == {"2001"}


async def test_logging_out_an_account_removes_its_cached_dates(multi_app):
    _session("tok-1", {"account_a": 1001, "account_b": 1002}, days=[14])
    await _dates(multi_app, "tok-1")

    async with _http(multi_app, "tok-1") as http:
        resp = await http.post("/api/auth/logout/account_a")

    assert resp.status_code == 200
    assert await _cache_owners(multi_app) == set()


async def test_rows_keyed_by_slot_name_are_dropped_at_startup(multi_app):
    from app.database import get_db, init_db, set_cached_message_dates

    db = await get_db()
    try:
        await set_cached_message_dates(db, "account_a", CHAT_ID, 2026, 3, "UTC", ["2026-03-14"])
        await set_cached_message_dates(db, "1001", CHAT_ID, 2026, 3, "UTC", ["2026-03-14"])
    finally:
        await db.close()

    await init_db()

    assert await _cache_owners(multi_app) == {"1001"}


async def test_cached_dates_older_than_the_session_lifetime_are_dropped(multi_app):
    from app.config import get_settings
    from app.main import cleanup_sessions

    _session("tok-1", {"account_a": 1001, "account_b": 1002}, days=[14])
    await _dates(multi_app, "tok-1")
    stale = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    async with aiosqlite.connect(multi_app.state.db_path) as db:
        await db.execute("UPDATE chat_date_cache SET cached_at = ?", (stale,))
        await db.commit()

    await cleanup_sessions(get_settings())

    assert await _cache_owners(multi_app) == set()
