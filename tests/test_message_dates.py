"""The message-date cache: what is stored, and when it goes stale."""

import pytest

from app.database import get_cached_message_dates, get_db, init_db, set_cached_message_dates


@pytest.fixture
async def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    await init_db()
    conn = await get_db()
    yield conn
    await conn.close()


async def test_cache_miss_returns_none(db):
    result = await get_cached_message_dates(db, "111", 123, 2026, 3, "UTC")
    assert result is None


async def test_cache_roundtrip(db):
    dates = ["2026-03-01", "2026-03-05", "2026-03-10"]
    await set_cached_message_dates(db, "111", 123, 2026, 3, "UTC", dates)
    result = await get_cached_message_dates(db, "111", 123, 2026, 3, "UTC", max_age_hours=24)
    assert result == dates


async def test_past_month_never_expires(db):
    dates = ["2025-01-15"]
    await set_cached_message_dates(db, "111", 123, 2025, 1, "UTC", dates)
    result = await get_cached_message_dates(db, "111", 123, 2025, 1, "UTC", max_age_hours=0)
    assert result == dates


async def test_time_zones_do_not_share_an_entry(db):
    await set_cached_message_dates(db, "111", 123, 2025, 1, "UTC", ["2025-01-15"])
    result = await get_cached_message_dates(db, "111", 123, 2025, 1, "Asia/Taipei")
    assert result is None
