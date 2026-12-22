"""Checkpoints on a hosted (multi-user) instance.

A hosted job records which message ids it transferred, under the user it
belongs to, so that running the same transfer again (after a server
restart, from another device) sends nothing twice. The rows hold ids and
job settings, never message content, and they do not outlive the user:
"delete my data" removes them, and so does the end of the user's last
session.
"""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from telethon import errors

from app.rate_limiter import RateLimiter

from .conftest import TEST_SERVER_SECRET
from .engine_harness import SOURCE_CHAT_ID, FakeAccounts, message, run_transfer, start_engine

ADA, GRACE = 111, 333  # hosted users (the Telegram id of their account A)


@pytest.fixture(autouse=True)
async def hosted_db(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    from app.database import init_db

    await init_db()
    return tmp_path / "test.db"


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


def _accounts(count: int = 2, account_a: int = ADA, account_b: int = 222) -> FakeAccounts:
    accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, count + 1)])
    accounts.account_ids = {"account_a": account_a, "account_b": account_b}
    return accounts


async def _job(owner: int | None, accounts: FakeAccounts | None = None, **config):
    accounts = accounts or _accounts()
    engine = start_engine(accounts, persist_checkpoints=True)
    return await run_transfer(accounts.messages, accounts=accounts, engine=engine, owner_user_id=owner, **config)


async def _rows(db_path, sql: str, *params) -> list[tuple]:
    async with aiosqlite.connect(db_path) as db:
        return [tuple(row) for row in await (await db.execute(sql, params)).fetchall()]


async def _add_session(db_path, user_id: int, last_active: datetime | None = None) -> None:
    now = (last_active or datetime.now(UTC)).isoformat()
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """INSERT INTO user_sessions
               (session_token_hash, user_id, key_id, encrypted_session_a, created_at, last_active)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (f"hash-{user_id}", user_id, user_id, b"blob", now, now),
        )
        await db.commit()


# ── What is recorded ──────────────────────────────────────────────────


async def test_a_hosted_job_is_recorded_under_its_user(hosted_db):
    run = await _job(ADA)

    assert await _rows(hosted_db, "SELECT owner_user_id, status, transferred_count FROM transfers") == [
        (ADA, "completed", 2)
    ]
    assert await _rows(hosted_db, "SELECT source_msg_id, status, error FROM messages ORDER BY source_msg_id") == [
        (1, "done", None),
        (2, "done", None),
    ]
    assert len(run.engine.job_id) == 32  # 8 characters collide once enough jobs exist


async def test_no_message_text_reaches_the_database(hosted_db):
    accounts = FakeAccounts([message(1, "the launch code is hunter2")])

    await _job(ADA, accounts)

    dump = "\n".join(sqlite3.connect(hosted_db).iterdump())
    assert "hunter2" not in dump


# ── Running the same transfer again ───────────────────────────────────


async def test_the_same_transfer_again_sends_nothing_and_says_why():
    await _job(ADA)

    again = await _job(ADA)

    assert again.accounts.forwarded_ids == []
    assert again.engine.status.value == "completed"
    assert again.engine.progress.already_transferred_count == 2
    assert again.events_of("job_completed")[0]["already_transferred"] == 2


async def test_only_what_is_left_is_sent_after_an_interruption():
    first = _accounts(count=5)
    first.dest.forward_messages.side_effect = [None, None, errors.UserDeactivatedError(request=None)]
    await _job(ADA, first)

    again = await _job(ADA, _accounts(count=5))

    assert first.forwarded_ids[:2] == [1, 2]
    assert again.accounts.forwarded_ids == [3, 4, 5]


async def test_another_users_records_never_count(hosted_db):
    await _job(GRACE)  # same Telegram account ids on record, but another hosted user

    mine = await _job(ADA)

    assert mine.accounts.forwarded_ids == [1, 2]
    assert mine.engine.progress.already_transferred_count == 0


async def test_single_user_records_never_count_for_a_hosted_user():
    await _job(None)

    hosted = await _job(ADA)

    assert hosted.accounts.forwarded_ids == [1, 2]


async def test_a_hosted_job_does_not_adopt_rows_without_a_route(hosted_db):
    async with aiosqlite.connect(hosted_db) as db:
        await db.execute(
            """INSERT INTO transfers (id, source_chat_id, mode, target_type, config_json, created_at, updated_at)
               VALUES ('old', ?, 'forward', 'saved_messages', '{}', 'then', 'then')""",
            (SOURCE_CHAT_ID,),
        )
        await db.execute(
            "INSERT INTO messages (transfer_id, source_msg_id, status, created_at) VALUES ('old', 1, 'done', 'then')"
        )
        await db.commit()

    run = await _job(ADA)

    assert run.accounts.forwarded_ids == [1, 2]
    assert await _rows(hosted_db, "SELECT source_account_id, owner_user_id FROM transfers WHERE id = 'old'") == [
        (None, None)
    ]


# ── Writing ───────────────────────────────────────────────────────────


async def test_two_users_jobs_record_at_the_same_time(hosted_db):
    ada = _accounts(count=40)
    grace = _accounts(count=40, account_a=GRACE, account_b=444)

    runs = await asyncio.gather(_job(ADA, ada), _job(GRACE, grace))

    assert [run.engine.status.value for run in runs] == ["completed", "completed"]
    assert await _rows(
        hosted_db,
        """SELECT t.owner_user_id, COUNT(*) FROM messages m JOIN transfers t ON t.id = m.transfer_id
           WHERE m.status = 'done' GROUP BY t.owner_user_id ORDER BY t.owner_user_id""",
    ) == [(ADA, 40), (GRACE, 40)]


async def test_a_message_that_was_sent_but_could_not_be_recorded_is_not_sent_again(monkeypatch):
    async def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("app.transfer_engine.record_message", locked)

    run = await _job(ADA)

    assert run.accounts.forwarded_ids == [1]
    assert run.engine.status.value == "failed"


# ── Removal ───────────────────────────────────────────────────────────


async def test_deleting_a_users_checkpoints_leaves_everyone_elses(hosted_db):
    from app.database import delete_transfers_of_owner, get_db

    await _job(ADA)
    await _job(GRACE)
    await _job(None)

    db = await get_db()
    try:
        await delete_transfers_of_owner(db, ADA)
    finally:
        await db.close()

    assert await _rows(hosted_db, "SELECT owner_user_id FROM transfers ORDER BY owner_user_id") == [(None,), (GRACE,)]
    assert await _rows(hosted_db, "SELECT COUNT(*) FROM messages") == [(4,)]


async def test_checkpoints_go_when_the_users_last_session_is_gone(hosted_db):
    from app.database import delete_orphaned_transfers, get_db

    await _job(ADA)  # no session row
    await _job(GRACE)
    await _add_session(hosted_db, GRACE)
    await _job(None)  # single-user rows have no owner and are never orphans

    db = await get_db()
    try:
        deleted = await delete_orphaned_transfers(db)
    finally:
        await db.close()

    assert deleted == 1
    assert await _rows(hosted_db, "SELECT owner_user_id FROM transfers ORDER BY owner_user_id") == [(None,), (GRACE,)]
    assert await _rows(hosted_db, "SELECT COUNT(*) FROM messages") == [(4,)]


async def test_session_cleanup_removes_the_checkpoints_of_an_expired_user(hosted_db):
    from app.config import get_settings
    from app.main import cleanup_sessions

    await _job(ADA)
    await _add_session(hosted_db, ADA, last_active=datetime.now(UTC) - timedelta(days=8))
    await _job(GRACE)
    await _add_session(hosted_db, GRACE)

    await cleanup_sessions(get_settings())

    assert await _rows(hosted_db, "SELECT owner_user_id FROM transfers") == [(GRACE,)]


async def test_delete_my_data_during_a_send_leaves_no_rows_behind(hosted_db):
    from app.models import TransferJobCreate
    from app.routes.user import delete_user_data
    from app.user_context import UserContext

    await _job(GRACE)
    accounts = _accounts(count=3)
    sending, release = asyncio.Event(), asyncio.Event()

    async def slow_forward(*args):
        sending.set()
        await release.wait()

    accounts.dest.forward_messages.side_effect = slow_forward
    accounts.session_manager.is_authorized = AsyncMock(return_value=False)
    accounts.session_manager.delete_relay_group = AsyncMock()
    accounts.session_manager.disconnect_all = AsyncMock()
    engine = start_engine(accounts, persist_checkpoints=True)
    ctx = UserContext(user_id=ADA, session_token="token-ada", session_manager=accounts.session_manager, engine=engine)
    ctx.live_forwarder = MagicMock(stop=AsyncMock())
    await engine.start(TransferJobCreate(source_chat_id=SOURCE_CHAT_ID, mode="forward"), owner_user_id=ADA)
    await sending.wait()

    deletion = asyncio.create_task(delete_user_data(ctx))
    await asyncio.sleep(0.02)
    release.set()  # the message in hand arrives, and is recorded, while the deletion waits
    await deletion

    assert await _rows(hosted_db, "SELECT owner_user_id FROM transfers") == [(GRACE,)]
    assert await _rows(
        hosted_db,
        "SELECT COUNT(*) FROM messages m JOIN transfers t ON t.id = m.transfer_id WHERE t.owner_user_id = ?",
        ADA,
    ) == [(0,)]
    assert engine.is_running is False


# ── Wiring ────────────────────────────────────────────────────────────


async def test_a_hosted_users_engine_keeps_checkpoints():
    from app.middleware import attach_runtime
    from app.user_context import UserContext

    ctx = UserContext(user_id=ADA, session_token="token-ada", session_manager=MagicMock())

    attach_runtime(ctx, MagicMock())

    assert ctx.engine._persist_checkpoints is True


async def test_a_job_started_over_the_api_belongs_to_the_caller(hosted_db):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    import app.user_context as uc
    from app.routes import setup as setup_routes
    from app.routes import transfer

    application = FastAPI()
    application.include_router(transfer.router)
    application.include_router(setup_routes.router)
    async with AsyncClient(transport=ASGITransport(app=application), base_url="https://test") as http:
        await http.post("/api/setup/credentials", json={"api_id": 1, "api_hash": "h"})
        ctx = uc.get_context(http.cookies.get("session_id"))
        ctx.user_id = ADA  # account A has logged in
        ctx.session_manager = MagicMock(is_authorized=AsyncMock(return_value=True))
        ctx.engine = MagicMock(start=AsyncMock(return_value="job-1"), is_running=False)

        resp = await http.post("/api/transfer/jobs", json={"source_chat_id": SOURCE_CHAT_ID, "mode": "forward"})

    assert resp.json() == {"job_id": "job-1"}
    assert ctx.engine.start.await_args.kwargs == {"owner_user_id": ADA}


async def test_upgrade_leaves_existing_jobs_without_an_owner(tmp_path, monkeypatch, init_db_at_version):
    from app import database

    monkeypatch.setenv("DB_PATH", str(tmp_path / "old.db"))
    monkeypatch.setattr("app.config._settings", None)
    await init_db_at_version(4)
    async with aiosqlite.connect(tmp_path / "old.db") as db:
        await db.execute(
            """INSERT INTO transfers (id, source_chat_id, status, created_at, updated_at)
               VALUES ('old-job', 100, 'completed', '2026-01-01', '2026-01-01')"""
        )
        await db.commit()

    await database.init_db()

    assert await _rows(tmp_path / "old.db", "SELECT id, owner_user_id FROM transfers") == [("old-job", None)]
    assert await _rows(tmp_path / "old.db", "PRAGMA user_version") == [(database.SCHEMA_VERSION,)]


# ── The daily cap after a restart ─────────────────────────────────────


def _daily_cap(monkeypatch, cap: int) -> None:
    """Set the cap after the database fixture has already loaded the settings."""
    monkeypatch.setenv("DAILY_MESSAGE_CAP", str(cap))
    monkeypatch.setattr("app.config._settings", None)


async def _start_and_wait_for_cap(owner: int | None, accounts: FakeAccounts):
    """Start a job on a new engine (as after a restart) and return it once it waits at the daily cap."""
    from app.models import TransferJobCreate

    engine = start_engine(accounts, persist_checkpoints=True)
    events: list[dict] = []
    original = engine._broadcast_sync

    def record(event_type: str, data: dict) -> None:
        events.append({"type": event_type, "data": dict(data)})
        original(event_type, data)

    engine._broadcast_sync = record
    await engine.start(TransferJobCreate(source_chat_id=SOURCE_CHAT_ID, mode="forward"), owner_user_id=owner)
    for _ in range(400):
        if any(event["type"] == "daily_cap" for event in events) or not engine.is_running:
            break
        await asyncio.sleep(0.005)
    return engine, [event["data"] for event in events if event["type"] == "daily_cap"]


async def test_messages_sent_before_a_restart_count_against_the_daily_cap(monkeypatch, hosted_db):
    _daily_cap(monkeypatch, 3)
    await _job(ADA, _accounts(count=2))  # two sent; then the process restarts and the limiter is new
    first_send = datetime.fromisoformat(
        (await _rows(hosted_db, "SELECT MIN(created_at) FROM messages WHERE status = 'done'"))[0][0]
    )

    accounts = _accounts(count=6)
    engine, cap_events = await _start_and_wait_for_cap(ADA, accounts)
    await engine.stop()

    assert accounts.forwarded_ids == [3]  # the third of the day; 1 and 2 were sent by the first job
    assert len(cap_events) == 1
    resume_at = datetime.fromisoformat(cap_events[0]["resume_at"])
    assert abs(resume_at - (first_send + timedelta(days=1))) < timedelta(seconds=2)


async def test_another_users_sends_do_not_use_up_my_daily_cap(monkeypatch):
    _daily_cap(monkeypatch, 3)
    await _job(GRACE, _accounts(count=3, account_a=GRACE, account_b=444))

    mine = await _job(ADA, _accounts(count=3))

    assert mine.accounts.forwarded_ids == [1, 2, 3]
    assert mine.events_of("daily_cap") == []


async def test_sends_older_than_a_day_do_not_count(monkeypatch, hosted_db):
    _daily_cap(monkeypatch, 3)
    await _job(ADA, _accounts(count=2))
    yesterday = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    async with aiosqlite.connect(hosted_db) as db:
        await db.execute("UPDATE messages SET created_at = ?", (yesterday,))
        await db.commit()

    again = await _job(ADA, _accounts(count=5))

    assert again.accounts.forwarded_ids == [3, 4, 5]
    assert again.events_of("daily_cap") == []
