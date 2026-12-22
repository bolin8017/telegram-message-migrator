"""The transfer loop, driven end to end against fake accounts.

These pin the behaviour the loop already has. Fixes to the loop start from
a failing test added here.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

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
    completed = run.events_of("job_completed")[0]
    assert {key: completed[key] for key in ("total", "transferred", "failed", "skipped", "remaining")} == {
        "total": 3,
        "transferred": 3,
        "failed": 0,
        "skipped": 0,
        "remaining": 0,
    }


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
    accounts.source.forward_messages.side_effect = errors.MessageIdInvalidError(request=None)  # deleted for everyone

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.status.value == "completed"
    assert run.engine.progress.mode == "forward"
    assert run.engine.progress.transferred_count == 2
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Message ID invalid or deleted"}]


async def test_history_hidden_from_the_destination_account_is_forwarded_through_the_relay_group():
    """A member who joined later may not see older messages of a supergroup."""
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])

    async def only_from_the_relay(dest, msg_id, source):
        if source != "relay-as-b":
            raise errors.MessageIdInvalidError(request=None)

    accounts.dest.forward_messages.side_effect = only_from_the_relay

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.mode == "relay_forward"
    assert run.engine.progress.transferred_count == 2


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


# ── Cancel takes effect promptly ──────────────────────────────────────


async def _wait_until(condition, timeout: float = 2.0) -> None:
    import asyncio

    async def poll():
        while not condition():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


async def _start(accounts: FakeAccounts, engine=None, **config):
    """Start a job without waiting for it; returns (engine, recorded events)."""
    from app.models import TransferJobCreate

    from .engine_harness import SOURCE_CHAT_ID

    engine = engine or start_engine(accounts)
    events: list[dict] = []
    original = engine._broadcast_sync

    def record(event_type: str, data: dict) -> None:
        events.append({"type": event_type, "data": dict(data)})
        original(event_type, data)

    engine._broadcast_sync = record
    config.setdefault("source_chat_id", SOURCE_CHAT_ID)
    config.setdefault("mode", "forward")
    await engine.start(TransferJobCreate(**config))
    return engine, events


async def _assert_ends_cancelled(engine, events) -> None:
    import asyncio

    await asyncio.wait_for(engine._task, timeout=1.0)
    assert engine.status.value == "cancelled"
    assert engine.is_running is False
    assert [e["type"] for e in events if e["type"].startswith("job_")] == ["job_cancelled"]


async def test_cancel_during_a_cooldown_ends_the_job_at_once(monkeypatch):
    import asyncio

    async def long_cooldown(self):
        self._batch_counter += 1
        await asyncio.sleep(30)

    monkeypatch.setattr(RateLimiter, "batch_cooldown", long_cooldown)
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    engine, events = await _start(accounts)
    await _wait_until(lambda: accounts.forwarded_ids == [1])

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert accounts.forwarded_ids == [1]


async def test_a_new_job_can_start_right_after_cancel(monkeypatch):
    import asyncio

    async def long_cooldown(self):
        self._batch_counter += 1
        await asyncio.sleep(30)

    monkeypatch.setattr(RateLimiter, "batch_cooldown", long_cooldown)
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    engine, _events = await _start(accounts)
    await _wait_until(lambda: accounts.forwarded_ids == [1])
    engine.cancel()
    await asyncio.wait_for(engine._task, timeout=1.0)

    second, _ = await _start(accounts, engine=engine)

    assert second.is_running is True
    second.cancel()
    await asyncio.wait_for(second._task, timeout=1.0)


async def test_cancel_during_a_flood_wait_ends_the_job_at_once():
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    accounts.dest.forward_messages.side_effect = errors.FloodWaitError(request=None, capture=600)
    engine, events = await _start(accounts)
    await _wait_until(lambda: any(e["type"] == "rate_limited" for e in events))

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert engine.progress.failed_count == 0


async def test_cancel_while_collecting_messages_ends_the_job_at_once():
    import asyncio

    accounts = FakeAccounts([message(1, "a")])
    collecting = asyncio.Event()

    async def slow_iter(chat, **kwargs):
        collecting.set()
        await asyncio.sleep(30)
        yield message(1, "a")

    accounts.source.iter_messages = slow_iter
    engine, events = await _start(accounts)
    await asyncio.wait_for(collecting.wait(), timeout=1.0)

    engine.cancel()

    await _assert_ends_cancelled(engine, events)


async def test_cancel_during_an_upload_aborts_the_upload():
    import asyncio
    from unittest.mock import AsyncMock

    photo = types.MessageMediaPhoto(
        photo=types.Photo(id=5, access_hash=5, file_reference=b"", date=None, sizes=[], dc_id=1)
    )
    msg = message(1, media=photo)
    msg.download_media = AsyncMock(return_value="/tmp/photo.jpg")
    accounts = FakeAccounts([msg, message(2, "after")], dest_sees_source=False, protected=True)
    uploading = asyncio.Event()
    chunks: list[int] = []

    async def slow_upload(entity, path, progress_callback=None, **kwargs):
        uploading.set()
        for sent in range(1, 1000):
            await asyncio.sleep(0.005)
            chunks.append(sent)
            progress_callback(sent, 1000)

    accounts.dest.send_file.side_effect = slow_upload
    engine, events = await _start(accounts, mode="copy")
    await asyncio.wait_for(uploading.wait(), timeout=1.0)

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert len(chunks) < 1000
    assert engine.progress.transferred_count == 0


async def test_cancel_while_waiting_for_a_job_slot_ends_the_job():
    import asyncio

    accounts = FakeAccounts([message(1, "a")])
    engine = start_engine(accounts, semaphore=asyncio.Semaphore(0))
    engine, events = await _start(accounts, engine=engine)
    await asyncio.sleep(0.01)

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert accounts.forwarded_ids == []


async def test_server_shutdown_cancellation_is_not_reported_as_a_user_cancel(monkeypatch):
    import asyncio

    async def long_cooldown(self):
        self._batch_counter += 1
        await asyncio.sleep(30)

    monkeypatch.setattr(RateLimiter, "batch_cooldown", long_cooldown)
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    engine, events = await _start(accounts)
    await _wait_until(lambda: accounts.forwarded_ids == [1])

    engine._task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await engine._task
    assert [e["type"] for e in events if e["type"].startswith("job_")] == []


# ── Checkpoints and counters ──────────────────────────────────────────


async def test_each_message_is_checkpointed_as_soon_as_it_is_transferred(tmp_path):
    import aiosqlite

    from app.database import init_db

    await init_db()
    accounts = FakeAccounts([message(1, "a"), message(2, "b"), message(3, "c")])
    seen_on_disk: dict[int, list[int]] = {}

    async def forward(dest, msg_id, source):
        async with aiosqlite.connect(tmp_path / "test.db") as other:
            cursor = await other.execute("SELECT source_msg_id FROM messages WHERE status = 'done' ORDER BY 1")
            seen_on_disk[msg_id] = [row[0] for row in await cursor.fetchall()]

    accounts.dest.forward_messages.side_effect = forward

    await run_transfer(accounts.messages, accounts=accounts, engine=start_engine(accounts, persist_checkpoints=True))

    assert seen_on_disk == {1: [], 2: [1], 3: [1, 2]}


async def test_a_failed_job_keeps_its_counts_in_the_history(tmp_path):
    import aiosqlite

    from app.database import init_db

    await init_db()
    accounts = FakeAccounts([message(1, "a"), message(2, "b"), message(3, "c")])

    async def forward(dest, msg_id, source):
        if msg_id == 2:
            raise errors.AuthKeyUnregisteredError(request=None)

    accounts.dest.forward_messages.side_effect = forward

    run = await run_transfer(
        accounts.messages, accounts=accounts, engine=start_engine(accounts, persist_checkpoints=True)
    )

    async with aiosqlite.connect(tmp_path / "test.db") as db:
        row = await (await db.execute("SELECT status, total_messages, transferred_count FROM transfers")).fetchone()
    assert run.engine.status.value == "failed"
    assert row == ("failed", 3, 1)


async def test_repeated_flood_waits_do_not_use_up_the_retry_attempts(monkeypatch):
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")
    monkeypatch.setenv("FLOOD_AUTO_PAUSE_COUNT", "99")
    accounts = FakeAccounts([message(1, "a")])
    attempts: list[int] = []

    async def flood_four_times(dest, msg_id, source):
        attempts.append(msg_id)
        if len(attempts) <= 4:
            raise errors.FloodWaitError(request=None, capture=1)

    accounts.dest.forward_messages.side_effect = flood_four_times

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert len(attempts) == 5
    assert run.engine.progress.transferred_count == 1
    assert run.engine.progress.failed_count == 0


async def test_a_job_asks_telegram_for_nothing_it_cannot_use():
    """The destination account's profile was fetched to read a creation date Telegram does not provide."""
    run = await run_transfer([message(1, "a")])

    assert run.accounts.dest.call_count == 0  # no raw request such as GetFullUserRequest
    assert run.engine.status.value == "completed"


# ── The daily cap ─────────────────────────────────────────────────────


@pytest.fixture
def clock(monkeypatch):
    """A clock the limiter and the engine read, moved forward by the engine's own waits."""
    import asyncio

    now = [1_800_000_000.0]
    waits: list[float] = []
    gate = asyncio.Event()  # a wait ends when this is set
    gate.set()

    async def sleep(self, seconds):
        waits.append(seconds)
        await gate.wait()
        now[0] += seconds

    monkeypatch.setattr("time.time", lambda: now[0])
    monkeypatch.setattr("app.transfer_engine.TransferEngine._sleep", sleep)
    return type("Clock", (), {"now": now, "waits": waits, "gate": gate})


async def test_job_waits_one_day_at_the_cap_and_continues_by_itself(monkeypatch, clock):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "2")

    run = await run_transfer([message(i, f"m{i}") for i in range(1, 6)])

    assert run.accounts.forwarded_ids == [1, 2, 3, 4, 5]
    assert run.engine.status.value == "completed"
    assert clock.waits == [86400.0, 86400.0]
    resume_times = [event["resume_at"] for event in run.events_of("daily_cap")]
    assert resume_times == ["2027-01-16T08:00:00+00:00", "2027-01-17T08:00:00+00:00"]
    assert run.engine.progress.daily_cap_resume_at is None
    assert run.engine.progress.last_error is None


async def test_status_says_when_a_job_waiting_at_the_cap_will_continue(monkeypatch, clock):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "1")
    clock.gate.clear()
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])

    engine, events = await _start(accounts)
    await _wait_until(lambda: any(e["type"] == "daily_cap" for e in events))

    assert engine.status.value == "running"
    assert engine.progress.daily_cap_resume_at == "2027-01-16T08:00:00+00:00"
    engine.cancel()
    clock.gate.set()
    await engine._task


async def test_pause_during_the_daily_wait_holds_after_the_window_reopens(monkeypatch, clock):
    import asyncio

    monkeypatch.setenv("DAILY_MESSAGE_CAP", "1")
    clock.gate.clear()
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    engine, events = await _start(accounts)
    await _wait_until(lambda: any(e["type"] == "daily_cap" for e in events))

    engine.pause()
    clock.gate.set()  # the window reopens while the job is paused
    await _wait_until(lambda: any(e["type"] == "job_paused" for e in events))
    await asyncio.sleep(0.02)
    sent_while_paused = list(accounts.forwarded_ids)
    engine.resume()
    await asyncio.wait_for(engine._task, timeout=1.0)

    assert sent_while_paused == [1]
    assert accounts.forwarded_ids == [1, 2]


async def test_cancel_while_waiting_for_the_daily_window_ends_the_job_at_once(monkeypatch):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "1")
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    engine, events = await _start(accounts)
    await _wait_until(lambda: any(e["type"] == "daily_cap" for e in events))

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert accounts.forwarded_ids == [1]


# ── Which way a message can be forwarded ─────────────────────────────


async def test_a_basic_group_is_forwarded_through_the_relay_group():
    """Message ids in basic groups count per account: account A's ids mean other messages to account B."""
    group = types.Chat(id=1000, title="old group", photo=None, participants_count=3, date=None, version=1)
    accounts = FakeAccounts([message(7, "a")], source_entity=group)

    run = await run_transfer(accounts.messages, accounts)

    assert run.engine.progress.mode == "relay_forward"
    accounts.source.forward_messages.assert_awaited_once_with("relay-as-a", 7, group)


async def test_relay_from_account_b_uses_each_accounts_own_view_of_the_group():
    """An access hash belongs to one account, so account B must send with its own."""
    accounts = FakeAccounts([message(7, "a")], dest_sees_source=False)
    accounts.session_manager.get_client = lambda key: accounts.source if key == "account_b" else accounts.dest

    await run_transfer(accounts.messages, accounts, source_account="account_b")

    assert accounts.source.forward_messages.await_args.args[0] == "relay-as-b"
    assert accounts.dest.forward_messages.await_args.args[2] == "relay-as-a"


async def test_chats_unknown_after_a_restart_are_looked_up_in_the_chat_list():
    accounts = FakeAccounts([message(1, "a")])
    channel = accounts.source_entity
    looked_up = []

    def chat_list(entity, chat_id):
        async def iter_dialogs(*args, **kwargs):
            looked_up.append(chat_id)
            yield MagicMock(id=chat_id, entity=entity)

        return iter_dialogs

    accounts.source.get_entity = AsyncMock(side_effect=ValueError("Could not find the input entity"))
    accounts.dest.get_entity = AsyncMock(side_effect=ValueError("Could not find the input entity"))
    accounts.source.iter_dialogs = chat_list(channel, 1000)
    accounts.dest.iter_dialogs = chat_list("source-as-b", 1000)

    run = await run_transfer(accounts.messages, accounts)

    assert run.engine.progress.mode == "forward"
    accounts.dest.forward_messages.assert_awaited_once_with("dest-self", 1, "source-as-b")
    assert looked_up == [1000, 1000]


# ── Lost connections ──────────────────────────────────────────────────


def _outage(client, *, failed_attempts: int = 0):
    """Take *client* offline; it comes back after this many failed attempts to connect."""
    state = {"online": False, "left": failed_attempts}

    async def connect():
        if state["left"]:
            state["left"] -= 1
            raise ConnectionError("no route to host")
        state["online"] = True

    client.is_connected = MagicMock(side_effect=lambda: state["online"])
    client.connect = AsyncMock(side_effect=connect)
    client.disconnect = AsyncMock()
    return state


def _raise(error: Exception | None) -> None:
    if error:
        raise error


def _with_file(msg_id: int):
    photo = types.Photo(
        id=msg_id,
        access_hash=1,
        file_reference=b"",
        date=None,
        sizes=[types.PhotoSize(type="x", w=10, h=10, size=100)],
        dc_id=1,
    )
    return message(msg_id, media=types.MessageMediaPhoto(photo=photo))


@pytest.fixture
def quick_reconnects(monkeypatch):
    monkeypatch.setattr("app.transfer_engine._RECONNECT_DELAY", 0.001)


async def test_a_job_waits_out_a_lost_connection_and_sends_everything(quick_reconnects):
    """Telethon gives up after a few attempts; from then on every request fails at once."""
    accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, 6)])
    outages = []

    async def forward(entity, msg_id, source):
        if msg_id == 2 and not outages:
            outages.append(_outage(accounts.dest, failed_attempts=4))
        if outages and not outages[0]["online"]:
            raise ConnectionError("Cannot send requests while disconnected")
        return MagicMock(id=msg_id)

    accounts.dest.forward_messages.side_effect = forward

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.status.value == "completed"
    assert run.engine.progress.transferred_count == 5
    assert run.engine.progress.failed_count == 0
    assert accounts.dest.connect.await_count == 5
    reported = [event["is_reconnecting"] for event in run.events_of("progress")]
    assert True in reported and reported[-1] is False


async def test_a_connection_lost_while_reading_the_chat_does_not_end_the_job(quick_reconnects):
    accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, 6)])
    read = accounts.source.iter_messages
    interrupted = []

    async def drop_after_two(chat, **kwargs):
        seen = 0
        async for msg in read(chat, **kwargs):
            if not interrupted and seen == 2:
                interrupted.append(_outage(accounts.source, failed_attempts=1))
                raise ConnectionError("Connection to Telegram failed 3 time(s)")
            seen += 1
            yield msg

    accounts.source.iter_messages = drop_after_two

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.accounts.forwarded_ids == [1, 2, 3, 4, 5]


async def test_cancel_while_the_connection_is_down_ends_the_job_at_once():
    accounts = FakeAccounts([message(1, "a"), message(2, "b")])
    accounts.dest.forward_messages.side_effect = ConnectionError("Cannot send requests while disconnected")
    engine, events = await _start(accounts)
    _outage(accounts.dest, failed_attempts=1000)
    await _wait_until(lambda: engine.progress.is_reconnecting)

    engine.cancel()

    await _assert_ends_cancelled(engine, events)


async def test_a_server_that_answers_with_an_error_while_reconnecting_is_asked_again(quick_reconnects):
    accounts = FakeAccounts([message(1, "a")])
    answers = [errors.InterdcCallErrorError(request=None, capture=2), None]
    accounts.dest.is_connected = MagicMock(side_effect=lambda: not answers)
    accounts.dest.connect = AsyncMock(side_effect=lambda: _raise(answers.pop(0)))
    accounts.dest.disconnect = AsyncMock()

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.transferred_count == 1
    accounts.dest.disconnect.assert_awaited_once()  # half connected is worse than not connected


async def test_a_connection_that_keeps_dropping_is_not_hammered(monkeypatch):
    accounts = FakeAccounts([message(1, "a")])
    waits = []
    drops = [1, 2, 3, 4]

    async def forward(entity, msg_id, source):
        if drops:
            drops.pop()
            _outage(accounts.dest)  # the next attempt to connect succeeds, and the request after it fails again
            raise ConnectionError("Connection closed")
        return MagicMock(id=1)

    async def sleep(engine, seconds):
        waits.append(seconds)

    monkeypatch.setattr("app.transfer_engine.TransferEngine._sleep", sleep)
    monkeypatch.setattr("app.transfer_engine._MAX_ATTEMPTS", 10)
    accounts.dest.forward_messages.side_effect = forward

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.transferred_count == 1
    assert waits[1::2] == [5, 10, 20]  # before connecting again; the others are between attempts to send


async def test_a_login_that_ended_during_the_outage_ends_the_job(quick_reconnects):
    accounts = FakeAccounts([message(1, "a")])
    accounts.dest.is_connected = MagicMock(return_value=False)
    accounts.dest.connect = AsyncMock(side_effect=errors.AuthKeyUnregisteredError(request=None))
    accounts.dest.disconnect = AsyncMock()

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.status.value == "failed"
    assert run.engine.account_error


@pytest.mark.parametrize("outage", [True, False], ids=["after an outage", "after the reference expired"])
async def test_files_are_asked_for_again_when_their_references_may_have_expired(quick_reconnects, outage):
    """Copying from a protected chat downloads files; what a message says about its file is valid for a while only."""
    accounts = FakeAccounts([_with_file(1), _with_file(2)], protected=True)
    reads = 0
    read = accounts.source.iter_messages

    def count_reads(chat, **kwargs):
        nonlocal reads
        if kwargs.get("min_id") is not None:
            reads += 1
        return read(chat, **kwargs)

    accounts.source.iter_messages = count_reads
    first_read_only = {"failed": False}

    async def download(**kwargs):
        if not first_read_only["failed"]:
            first_read_only["failed"] = True
            if outage:
                _outage(accounts.source)
                raise ConnectionError("Cannot send requests while disconnected")
            raise errors.FileReferenceExpiredError(request=None)
        assert reads >= 2, "the file was asked for with the reference from before"
        return "/tmp/file.jpg"

    for msg in accounts.messages:
        msg.download_media = download

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy")

    assert run.engine.progress.transferred_count == 2
    assert run.engine.progress.failed_count == 0


async def test_cancelling_while_files_are_asked_for_again_ends_the_job(quick_reconnects):
    """Telethon refuses requests during a FloodWait without yielding; a loop around that would block the server."""
    accounts = FakeAccounts([_with_file(1)], protected=True)
    accounts.messages[0].download_media = AsyncMock(side_effect=errors.FileReferenceExpiredError(request=None))
    read = accounts.source.iter_messages
    refused = []

    async def limited(chat, **kwargs):
        if accounts.messages[0].download_media.await_count:
            refused.append(1)
            assert len(refused) < 50, "asked again and again after the cancel"
            raise errors.FloodWaitError(request=None, capture=600)
        async for msg in read(chat, **kwargs):
            yield msg

    accounts.source.iter_messages = limited
    engine, events = await _start(accounts, mode="copy")
    await _wait_until(lambda: refused)

    engine.cancel()

    await _assert_ends_cancelled(engine, events)
    assert len(refused) == 1


async def test_slow_mode_is_waited_out_without_slowing_the_job_down(monkeypatch):
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")
    monkeypatch.setenv("FLOOD_AUTO_PAUSE_COUNT", "1")
    accounts = FakeAccounts([message(1, "a")])
    accounts.dest.forward_messages.side_effect = [
        errors.SlowModeWaitError(request=None, capture=90),
        MagicMock(id=1),
    ]

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.transferred_count == 1
    assert run.events_of("auto_paused") == []
