"""The transfer loop, driven end to end against fake accounts.

These pin the behaviour the loop already has. Fixes to the loop start from
a failing test added here.
"""

from datetime import UTC, datetime

import pytest
from telethon import errors
from telethon.tl import types

from app.rate_limiter import RateLimiter

from .engine_harness import FakeAccounts, message, run_transfer, start_engine


@pytest.fixture(autouse=True)
def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    """Keep the limiter's bookkeeping but skip its sleeps."""

    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


async def test_forward_mode_forwards_every_message_oldest_first():
    run = await run_transfer([message(3, "c"), message(1, "a"), message(2, "b")])

    assert run.accounts.forwarded_ids == [1, 2, 3]
    assert run.engine.status.value == "completed"
    assert run.events_of("job_completed") == [
        {
            "total": 3,
            "transferred": 3,
            "failed": 0,
            "skipped": 0,
            "elapsed": run.events_of("job_completed")[0]["elapsed"],
        }
    ]


async def test_service_messages_are_not_transferred():
    joined = message(2, action=types.MessageActionChatJoinedByLink(inviter_id=1))

    run = await run_transfer([message(1, "a"), joined, message(3, "c")])

    assert run.accounts.forwarded_ids == [1, 3]
    assert run.engine.progress.total_messages == 2


async def test_date_range_selects_whole_days_inclusive():
    msgs = [
        message(1, "before", date=datetime(2026, 3, 9, 23, 59, tzinfo=UTC)),
        message(2, "first day", date=datetime(2026, 3, 10, 0, 0, tzinfo=UTC)),
        message(3, "last day", date=datetime(2026, 3, 11, 23, 59, tzinfo=UTC)),
        message(4, "after", date=datetime(2026, 3, 12, 0, 0, 1, tzinfo=UTC)),
    ]

    run = await run_transfer(
        msgs,
        date_from=datetime(2026, 3, 10, 0, 0, 0, tzinfo=UTC),
        date_to=datetime(2026, 3, 11, 23, 59, 59, tzinfo=UTC),
    )

    assert run.accounts.forwarded_ids == [2, 3]


async def test_blacklisted_keyword_skips_the_message():
    run = await run_transfer(
        [message(1, "keep me"), message(2, "this is SPAM"), message(3, "keep too")], keyword_blacklist="spam"
    )

    assert run.accounts.forwarded_ids == [1, 3]
    assert run.engine.progress.skipped_count == 1


async def test_whitelist_keeps_only_matching_text_messages():
    run = await run_transfer([message(1, "invoice 42"), message(2, "hello")], keyword_whitelist="invoice, receipt")

    assert run.accounts.forwarded_ids == [1]


async def test_copy_mode_sends_text_as_a_new_message():
    run = await run_transfer([message(1, "hello"), message(2, "world")], mode="copy")

    assert run.accounts.sent_texts == ["hello", "world"]
    assert run.accounts.forwarded_ids == []


async def test_cancel_stops_before_the_remaining_messages():
    accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, 6)])
    engine = start_engine(accounts)

    async def forward_then_cancel(dest, msg_id, source):
        if msg_id == 2:
            engine.cancel()

    accounts.dest.forward_messages.side_effect = forward_then_cancel

    run = await run_transfer(accounts.messages, accounts=accounts, engine=engine)

    assert run.accounts.forwarded_ids == [1, 2]
    assert run.engine.status.value == "cancelled"
    assert len(run.events_of("job_cancelled")) == 1


async def test_flood_wait_is_waited_out_and_the_message_retried(monkeypatch):
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    attempts: list[int] = []

    async def flood_once(dest, msg_id, source):
        attempts.append(msg_id)
        if attempts.count(msg_id) == 1 and msg_id == 1:
            raise errors.FloodWaitError(request=None, capture=7)

    accounts.dest.forward_messages.side_effect = flood_once

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert attempts == [1, 1, 2]
    assert run.events_of("rate_limited") == [{"wait_seconds": 7}]
    assert run.engine.progress.transferred_count == 2


async def test_a_message_telegram_refuses_is_skipped_and_the_job_continues():
    accounts = FakeAccounts([message(1, "a"), message(2, "b"), message(3, "c")])

    async def refuse_second(dest, msg_id, source):
        if msg_id == 2:
            raise errors.MessageIdInvalidError(request=None)

    accounts.dest.forward_messages.side_effect = refuse_second

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.status.value == "completed"
    assert run.engine.progress.transferred_count == 2
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Message ID invalid or deleted"}]


async def test_a_second_job_to_the_same_target_skips_what_was_already_transferred():
    from app.database import init_db

    await init_db()
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    persisted = await run_transfer(
        accounts.messages,
        accounts=accounts,
        engine=start_engine(accounts, persist_checkpoints=True),
        target_type="manual",
        target_chat_id=555,
    )
    more = FakeAccounts([message(1, "a"), message(2, "b"), message(3, "c")])

    rerun = await run_transfer(
        more.messages,
        accounts=more,
        engine=start_engine(more, persist_checkpoints=True),
        target_type="manual",
        target_chat_id=555,
    )

    assert persisted.accounts.forwarded_ids == [1, 2]
    assert rerun.accounts.forwarded_ids == [3]
    assert rerun.engine.progress.skipped_count == 2
