"""Calendar days are the user's days, not UTC days.

A message sent at 02:00 on the 15th in Taipei is 18:00 UTC on the 14th. The
calendar marks the days that have messages and only lets those be picked,
so it has to count days in the time zone the user sees in Telegram.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.routes import chats

from .conftest import TEST_API_HASH, TEST_API_ID
from .engine_harness import FakeAccounts, message

CHAT = 1000


@pytest.fixture
async def calendar_app(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    from app.database import init_db

    await init_db()

    def build(messages):
        accounts = FakeAccounts(messages)
        total = MagicMock()
        total.total = len(messages)
        accounts.source.get_messages = AsyncMock(return_value=total)
        sm = MagicMock()
        sm.is_authorized = AsyncMock(return_value=True)
        sm.get_client = MagicMock(return_value=accounts.source)
        sm.get_account_id = AsyncMock(return_value=111)
        application = FastAPI()
        application.include_router(chats.router)
        application.state.session_manager = sm
        return application, accounts

    return build


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


def _at(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


async def _dates(application, **params) -> list[str]:
    async with _http(application) as http:
        resp = await http.get(f"/api/chats/account_a/{CHAT}/message-dates", params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()["dates"]


async def test_a_late_evening_utc_message_falls_on_the_next_day_in_taipei(calendar_app):
    application, _ = calendar_app([message(1, "hi", date=_at(2026, 3, 14, 18, 0))])

    utc = await _dates(application, year=2026, month=3)
    taipei = await _dates(application, year=2026, month=3, tz="Asia/Taipei")

    assert utc == ["2026-03-14"]
    assert taipei == ["2026-03-15"]


async def test_month_boundaries_follow_the_users_time_zone(calendar_app):
    application, _ = calendar_app([message(1, "hi", date=_at(2026, 2, 28, 17, 0))])  # 1 March, 01:00 in Taipei

    march_taipei = await _dates(application, year=2026, month=3, tz="Asia/Taipei")
    february_taipei = await _dates(application, year=2026, month=2, tz="Asia/Taipei")
    march_utc = await _dates(application, year=2026, month=3)

    assert march_taipei == ["2026-03-01"]
    assert february_taipei == []
    assert march_utc == []


async def test_days_are_cached_per_time_zone(calendar_app):
    application, accounts = calendar_app([message(1, "hi", date=_at(2026, 3, 14, 18, 0))])
    await _dates(application, year=2026, month=3, tz="Asia/Taipei")
    reads_after_first = len(accounts.reads)

    again = await _dates(application, year=2026, month=3, tz="Asia/Taipei")
    other_zone = await _dates(application, year=2026, month=3, tz="America/New_York")

    assert again == ["2026-03-15"]
    assert other_zone == ["2026-03-14"]
    assert len(accounts.reads) == reads_after_first + 1  # only the other zone needed a read


async def test_an_unknown_time_zone_is_a_validation_error(calendar_app):
    application, _ = calendar_app([])

    async with _http(application) as http:
        resp = await http.get(
            f"/api/chats/account_a/{CHAT}/message-dates", params={"year": 2026, "month": 3, "tz": "Mars/Olympus"}
        )

    assert resp.status_code == 422


async def test_first_and_last_day_of_a_chat_are_given_in_the_users_time_zone(calendar_app):
    application, _ = calendar_app(
        [message(1, "first", date=_at(2026, 1, 31, 20, 0)), message(2, "last", date=_at(2026, 3, 14, 18, 0))]
    )

    async with _http(application) as http:
        resp = await http.get(f"/api/chats/account_a/{CHAT}/date-range", params={"tz": "Asia/Taipei"})

    assert (resp.json()["earliest"], resp.json()["latest"]) == ("2026-02-01", "2026-03-15")


async def test_upgrade_gives_the_cache_a_time_zone_and_drops_old_rows(tmp_path, monkeypatch):
    from app import database

    path = tmp_path / "old.db"
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    await database.init_db()
    # Put the cache table back the way schema version 2 had it, with a row.
    async with aiosqlite.connect(path) as db:
        await db.executescript(
            """
            DROP TABLE chat_date_cache;
            CREATE TABLE chat_date_cache (
                account TEXT NOT NULL, chat_id INTEGER NOT NULL, year INTEGER NOT NULL, month INTEGER NOT NULL,
                dates_json TEXT NOT NULL, cached_at TEXT NOT NULL,
                PRIMARY KEY (account, chat_id, year, month)
            );
            INSERT INTO chat_date_cache VALUES ('111', 1000, 2026, 3, '["2026-03-14"]', '2026-03-20T00:00:00+00:00');
            PRAGMA user_version = 2;
            """
        )

    await database.init_db()

    async with aiosqlite.connect(path) as db:
        columns = [row[1] for row in await (await db.execute("PRAGMA table_info(chat_date_cache)")).fetchall()]
        rows = await (await db.execute("SELECT COUNT(*) FROM chat_date_cache")).fetchone()
        version = await (await db.execute("PRAGMA user_version")).fetchone()
    assert "tz" in columns
    assert rows[0] == 0
    assert version[0] == database.SCHEMA_VERSION
