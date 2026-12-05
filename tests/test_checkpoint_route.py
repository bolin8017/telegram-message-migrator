"""Which earlier transfers count as "already done".

A message is skipped only if it was already transferred along the same
route: from the same Telegram account's chat to the same destination
(account, and Saved Messages or a specific chat). The same chat sent
somewhere else, or read from a different account, is a different route.
"""

import aiosqlite
import pytest

from app.rate_limiter import RateLimiter

from .engine_harness import FakeAccounts, message, run_transfer, start_engine


@pytest.fixture(autouse=True)
async def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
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


async def _job(account_ids: dict | None = None, **config):
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    if account_ids:
        accounts.account_ids = account_ids
    engine = start_engine(accounts, persist_checkpoints=True)
    return await run_transfer(accounts.messages, accounts=accounts, engine=engine, **config)


async def test_the_same_route_again_skips_what_was_transferred():
    await _job(target_type="manual", target_chat_id=555)

    again = await _job(target_type="manual", target_chat_id=555)

    assert again.accounts.forwarded_ids == []
    assert again.engine.progress.skipped_count == 2


async def test_a_different_destination_chat_is_a_different_route():
    await _job(target_type="manual", target_chat_id=555)

    other_chat = await _job(target_type="manual", target_chat_id=777)

    assert other_chat.accounts.forwarded_ids == [1, 2]


async def test_saved_messages_is_its_own_destination():
    await _job(target_type="manual", target_chat_id=555)

    saved = await _job(target_type="saved_messages")
    saved_again = await _job(target_type="saved_messages")

    assert saved.accounts.forwarded_ids == [1, 2]
    assert saved_again.accounts.forwarded_ids == []


async def test_the_same_chat_id_read_from_another_telegram_account_is_a_different_route():
    await _job(target_type="saved_messages")

    other_source = await _job(account_ids={"account_a": 999, "account_b": 222}, target_type="saved_messages")

    assert other_source.accounts.forwarded_ids == [1, 2]


async def test_a_different_destination_account_is_a_different_route():
    await _job(target_type="saved_messages")

    other_dest = await _job(account_ids={"account_a": 111, "account_b": 888}, target_type="saved_messages")

    assert other_dest.accounts.forwarded_ids == [1, 2]


async def test_transfers_recorded_before_routes_existed_still_count(engine_settings):
    """Rows written by earlier versions have no account ids; the first job adopts them."""
    async with aiosqlite.connect(engine_settings) as db:
        await db.execute(
            """INSERT INTO transfers (id, source_chat_id, dest_chat_id, mode, target_type, status, config_json,
                                      created_at, updated_at)
               VALUES ('old-job', 1000, 555, 'forward', 'manual', 'completed', '{"source_account": "account_a"}',
                       '2026-01-01', '2026-01-01')"""
        )
        await db.execute(
            """INSERT INTO messages (transfer_id, source_msg_id, status, created_at)
               VALUES ('old-job', 1, 'done', '2026-01-01')"""
        )
        await db.commit()

    run = await _job(target_type="manual", target_chat_id=555)

    assert run.accounts.forwarded_ids == [2]
