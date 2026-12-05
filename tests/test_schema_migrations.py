"""The database carries a schema version and is upgraded in ordered steps.

``PRAGMA user_version`` records how many migrations have been applied.
Opening a database written by a newer build must fail loudly instead of
running against a schema this build does not understand.
"""

import aiosqlite
import pytest

from app import database

ALL_TABLES = {"transfers", "messages", "user_sessions", "relay_groups", "chat_date_cache"}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    return str(path)


async def _version(path: str) -> int:
    async with aiosqlite.connect(path) as db:
        return (await (await db.execute("PRAGMA user_version")).fetchone())[0]


async def _tables(path: str) -> set[str]:
    async with aiosqlite.connect(path) as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        return {row[0] for row in await cursor.fetchall()}


async def test_new_database_is_created_at_the_current_version(db_path):
    await database.init_db()

    assert await _version(db_path) == database.SCHEMA_VERSION
    assert await _tables(db_path) == ALL_TABLES


@pytest.mark.parametrize("single_user", ["true", "false"])
async def test_both_modes_share_one_schema(db_path, monkeypatch, single_user):
    monkeypatch.setenv("SINGLE_USER_MODE", single_user)
    monkeypatch.setenv("SERVER_SECRET", "s" * 32)

    await database.init_db()

    assert await _tables(db_path) == ALL_TABLES


async def test_database_from_before_versioning_is_upgraded_and_keeps_its_rows(db_path):
    async with aiosqlite.connect(db_path) as db:
        await db.executescript(
            """
            CREATE TABLE transfers (
                id TEXT PRIMARY KEY, source_chat_id INTEGER NOT NULL, dest_chat_id INTEGER,
                mode TEXT NOT NULL DEFAULT 'forward', target_type TEXT NOT NULL DEFAULT 'saved_messages',
                status TEXT NOT NULL DEFAULT 'pending', config_json TEXT NOT NULL DEFAULT '{}',
                total_messages INTEGER NOT NULL DEFAULT 0, transferred_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0, skipped_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO transfers (id, source_chat_id, status, created_at, updated_at)
                VALUES ('old-job', 100, 'completed', '2026-01-01', '2026-01-01');
            """
        )

    await database.init_db()

    assert await _version(db_path) == database.SCHEMA_VERSION
    async with aiosqlite.connect(db_path) as db:
        rows = await (await db.execute("SELECT id, status FROM transfers")).fetchall()
    assert rows == [("old-job", "completed")]


async def test_database_from_a_newer_build_is_refused(db_path):
    async with aiosqlite.connect(db_path) as db:
        await db.execute(f"PRAGMA user_version = {database.SCHEMA_VERSION + 1}")

    with pytest.raises(database.SchemaVersionError, match="newer"):
        await database.init_db()


async def test_a_failing_migration_leaves_the_database_at_the_previous_version(db_path, monkeypatch):
    await database.init_db()
    broken = [*database._MIGRATIONS, ["CREATE TABLE half_done (x)", "THIS IS NOT SQL"]]
    monkeypatch.setattr(database, "_MIGRATIONS", broken)
    monkeypatch.setattr(database, "SCHEMA_VERSION", len(broken))

    with pytest.raises(aiosqlite.OperationalError):
        await database.init_db()

    assert await _version(db_path) == len(broken) - 1
    assert "half_done" not in await _tables(db_path)


async def test_running_init_twice_changes_nothing(db_path):
    await database.init_db()
    before = await _tables(db_path)

    await database.init_db()

    assert await _tables(db_path) == before
    assert await _version(db_path) == database.SCHEMA_VERSION
