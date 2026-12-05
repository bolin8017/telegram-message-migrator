"""How the loop reads the source chat.

The job first makes one pass over the history and keeps a plan: the ids of
the messages to transfer, oldest first. Forwarding needs nothing more than
an id. Copying needs the message itself, which is read again in small id
ranges as the job reaches them. No message objects are held for the whole
job, and a job that hits the per-job limit says so.
"""

import asyncio
import gc
import weakref
from datetime import UTC, datetime

import pytest
from telethon import errors
from telethon.tl import types

from app.rate_limiter import RateLimiter
from app.transfer_engine import TransferEngine

from .engine_harness import FakeAccounts, message, run_transfer, start_engine


@pytest.fixture(autouse=True)
def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


def _chat(count: int) -> list:
    return [message(i, f"m{i}") for i in range(1, count + 1)]


# ── The per-job limit ─────────────────────────────────────────────────


async def test_there_is_no_limit_unless_one_is_configured():
    engine = TransferEngine(session_manager=None)

    run = await run_transfer(_chat(120))

    assert engine._max_messages is None
    assert run.accounts.forwarded_ids == list(range(1, 121))


async def test_a_job_over_the_limit_transfers_the_oldest_messages_and_reports_the_rest():
    accounts = FakeAccounts(_chat(10))
    engine = start_engine(accounts, max_messages=4)

    run = await run_transfer(accounts.messages, accounts=accounts, engine=engine)

    assert run.accounts.forwarded_ids == [1, 2, 3, 4]
    assert run.engine.status.value == "completed"
    assert run.engine.progress.remaining_count == 6
    assert run.engine.progress.remaining_from == "2026-03-01"
    completed = run.events_of("job_completed")[0]
    assert (completed["transferred"], completed["remaining"], completed["remaining_from"]) == (4, 6, "2026-03-01")


async def test_a_job_within_the_limit_reports_nothing_remaining():
    accounts = FakeAccounts(_chat(4))

    run = await run_transfer(accounts.messages, accounts=accounts, engine=start_engine(accounts, max_messages=4))

    assert run.engine.progress.remaining_count == 0
    assert run.events_of("job_completed")[0]["remaining"] == 0


# ── What stays in memory ──────────────────────────────────────────────


async def test_forwarding_does_not_keep_message_objects_for_the_whole_job():
    alive: list[weakref.ref] = []
    accounts = FakeAccounts([])

    async def generated_history(chat, **kwargs):
        for msg_id in range(300, 0, -1):
            msg = message(msg_id, f"m{msg_id}")
            alive.append(weakref.ref(msg))
            yield msg

    accounts.source.iter_messages = generated_history
    held_during_transfer: list[int] = []

    async def forward(dest, msg_id, source):
        if msg_id == 150:
            gc.collect()
            held_during_transfer.append(sum(1 for ref in alive if ref() is not None))

    accounts.dest.forward_messages.side_effect = forward

    run = await run_transfer([], accounts=accounts)

    assert run.engine.progress.transferred_count == 300
    assert held_during_transfer == [0]


async def test_copying_reads_messages_again_in_small_id_ranges_as_it_goes(monkeypatch):
    monkeypatch.setattr("app.transfer_engine._COPY_WINDOW", 3)
    accounts = FakeAccounts(_chat(7))

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy")

    ranges = [(read["min_id"], read["max_id"]) for read in accounts.reads[1:]]
    assert run.accounts.sent_texts == [f"m{i}" for i in range(1, 8)]
    assert ranges == [(0, 4), (3, 7), (6, 8)]
    accounts.source.get_messages.assert_not_called()  # no fetch-by-id, only history reads


async def test_a_message_deleted_before_its_turn_is_skipped_with_a_reason(monkeypatch):
    monkeypatch.setattr("app.transfer_engine._COPY_WINDOW", 2)
    accounts = FakeAccounts(_chat(4))
    original = accounts.source.iter_messages

    async def history_losing_message_three(chat, **kwargs):
        async for msg in original(chat, **kwargs):
            if kwargs.get("max_id") and msg.id == 3:
                continue  # gone by the time the copy pass reaches it
            yield msg

    accounts.source.iter_messages = history_losing_message_three

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy")

    assert run.accounts.sent_texts == ["m1", "m2", "m4"]
    assert run.events_of("message_skipped") == [{"message_id": 3, "reason": "Message no longer exists"}]
    assert run.engine.status.value == "completed"


# ── Rate limits while reading ─────────────────────────────────────────


async def test_flood_wait_while_collecting_resumes_where_it_stopped():
    accounts = FakeAccounts(_chat(6))
    original = accounts.source.iter_messages
    interrupted = []

    async def flood_after_two(chat, **kwargs):
        async for msg in original(chat, **kwargs):
            if msg.id == 4 and not interrupted:
                interrupted.append(True)
                raise errors.FloodWaitError(request=None, capture=90)
            yield msg

    accounts.source.iter_messages = flood_after_two

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.accounts.forwarded_ids == [1, 2, 3, 4, 5, 6]
    assert run.events_of("rate_limited") == [{"wait_seconds": 90}]
    assert [read["offset_id"] for read in accounts.reads] == [0, 5]


async def test_flood_wait_while_reading_for_copy_is_waited_out(monkeypatch):
    monkeypatch.setattr("app.transfer_engine._COPY_WINDOW", 10)
    accounts = FakeAccounts(_chat(3))
    original = accounts.source.iter_messages
    floods = []

    async def flood_on_first_range_read(chat, **kwargs):
        if kwargs.get("max_id") and not floods:
            floods.append(True)
            raise errors.FloodWaitError(request=None, capture=75)
        async for msg in original(chat, **kwargs):
            yield msg

    accounts.source.iter_messages = flood_on_first_range_read

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy")

    assert run.accounts.sent_texts == ["m1", "m2", "m3"]
    assert run.events_of("rate_limited") == [{"wait_seconds": 75}]


# ── Relay forwarding and its fallback to copy ─────────────────────────


async def test_relay_forward_goes_through_the_relay_group():
    accounts = FakeAccounts(_chat(2), dest_sees_source=False)

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.mode == "relay_forward"
    assert [call.args[:2] for call in accounts.source.forward_messages.call_args_list] == [
        ("relay-as-a", 1),
        ("relay-as-a", 2),
    ]
    assert [call.args for call in accounts.dest.forward_messages.call_args_list] == [
        ("dest-self", 9001, "relay-as-b"),
        ("dest-self", 9002, "relay-as-b"),
    ]


async def test_a_chat_that_forbids_forwarding_falls_back_to_copy_for_the_rest_of_the_job():
    accounts = FakeAccounts(_chat(3), dest_sees_source=False)
    accounts.source.forward_messages.side_effect = errors.ChatForwardsRestrictedError(request=None)

    run = await run_transfer(accounts.messages, accounts=accounts)

    assert run.engine.progress.mode == "copy"
    assert run.accounts.sent_texts == ["m1", "m2", "m3"]
    assert accounts.source.forward_messages.await_count == 1
    assert run.engine.progress.transferred_count == 3


# ── Filters that depend on the message, applied in the plan ───────────


async def test_file_size_limit_skips_larger_files_in_copy_mode():
    from unittest.mock import AsyncMock

    def document(size: int):
        return types.MessageMediaDocument(
            document=types.Document(
                id=size,
                access_hash=1,
                file_reference=b"",
                date=None,
                mime_type="application/zip",
                size=size,
                dc_id=1,
                attributes=[],
            )
        )

    small = message(1, media=document(1 * 1024 * 1024))
    big = message(2, media=document(9 * 1024 * 1024))
    for msg in (small, big):
        msg.download_media = AsyncMock(return_value=f"/tmp/file{msg.id}.zip")
    accounts = FakeAccounts([small, big, message(3, "text")])

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy", max_file_size_mb=5)

    assert [call.args[1] for call in accounts.dest.send_file.call_args_list] == ["/tmp/file1.zip"]
    assert run.accounts.sent_texts == ["text"]
    assert run.engine.progress.skipped_count == 1


async def test_date_filter_reads_no_further_back_than_it_needs():
    msgs = [message(i, f"m{i}", date=datetime(2026, 3, i, 12, tzinfo=UTC)) for i in range(1, 11)]
    accounts = FakeAccounts(msgs)
    seen: list[int] = []
    original = accounts.source.iter_messages

    async def recording(chat, **kwargs):
        async for msg in original(chat, **kwargs):
            seen.append(msg.id)
            yield msg

    accounts.source.iter_messages = recording

    run = await run_transfer(
        msgs,
        accounts=accounts,
        date_from=datetime(2026, 3, 8, tzinfo=UTC),
        date_to=datetime(2026, 3, 9, 23, 59, 59, tzinfo=UTC),
    )

    assert run.accounts.forwarded_ids == [8, 9]
    assert seen == [10, 9, 8, 7]


async def test_cancel_during_the_copy_read_ends_the_job_at_once(monkeypatch):
    monkeypatch.setattr("app.transfer_engine._COPY_WINDOW", 10)
    accounts = FakeAccounts(_chat(3))
    original = accounts.source.iter_messages
    reading = asyncio.Event()

    async def slow_range_read(chat, **kwargs):
        if kwargs.get("max_id"):
            reading.set()
            await asyncio.sleep(30)
        async for msg in original(chat, **kwargs):
            yield msg

    accounts.source.iter_messages = slow_range_read
    engine = start_engine(accounts)
    task = asyncio.create_task(run_transfer(accounts.messages, accounts=accounts, engine=engine, mode="copy"))
    await asyncio.wait_for(reading.wait(), timeout=1.0)

    engine.cancel()

    run = await asyncio.wait_for(task, timeout=1.0)
    assert run.engine.status.value == "cancelled"
