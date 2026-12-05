"""Shared fixtures and constants for the test suite."""

import pytest

import app.user_context

# ── Test constants ────────────────────────────────────────────────────

TEST_API_ID = "12345"
TEST_API_HASH = "abc123"
TEST_SERVER_SECRET = "a" * 32


# ── Shared autouse fixtures ──────────────────────────────────────────


@pytest.fixture(autouse=True)
def reset_settings_cache(monkeypatch):
    """Clear the module-level _settings cache before each test.

    This ensures each test can configure its own environment variables
    without leaking state from a previous test's Settings instantiation.
    """
    monkeypatch.setattr("app.config._settings", None)


@pytest.fixture(autouse=True)
def clear_user_context_registry():
    """Ensure the user context registry is clean between tests."""
    app.user_context._contexts.clear()
    yield
    app.user_context._contexts.clear()


@pytest.fixture
def init_db_at_version(monkeypatch):
    """Create the database as an older build would have: only the first *n* migrations.

    Tests that check an upgrade use this for the starting point, then call the
    real ``init_db()``; the temporary limit is lifted when this fixture's
    returned coroutine finishes.
    """
    from app import database

    async def create(version: int) -> None:
        all_migrations = database._MIGRATIONS
        with monkeypatch.context() as patch:
            patch.setattr(database, "_MIGRATIONS", all_migrations[:version])
            patch.setattr(database, "SCHEMA_VERSION", version)
            await database.init_db()

    return create
