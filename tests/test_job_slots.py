"""Job slots on a hosted instance.

At most ``MAX_CONCURRENT_JOBS`` jobs run at once; the rest queue. A job
that is only waiting, paused or at its daily cap, does not keep a slot:
that wait can last a day, and other users' jobs would queue behind it.
"""

import asyncio

import pytest

from app.models import TransferJobCreate
from app.rate_limiter import RateLimiter
from app.transfer_engine import TransferEngine

from .engine_harness import SOURCE_CHAT_ID, FakeAccounts, message


@pytest.fixture(autouse=True)
def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "1")


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


class Job:
    """One user's job on the shared slot pool."""

    def __init__(self, slots: asyncio.Semaphore, count: int):
        self.accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, count + 1)])
        self.engine = TransferEngine(
            session_manager=self.accounts.session_manager, semaphore=slots, persist_checkpoints=False
        )
        self.events: list[str] = []
        original = self.engine._broadcast_sync

        def record(event_type: str, data: dict) -> None:
            self.events.append(event_type)
            original(event_type, data)

        self.engine._broadcast_sync = record

    async def start(self) -> "Job":
        await self.engine.start(TransferJobCreate(source_chat_id=SOURCE_CHAT_ID, mode="forward"))
        return self

    async def reaches(self, event: str) -> None:
        async def poll():
            while event not in self.events:
                await asyncio.sleep(0.005)

        await asyncio.wait_for(poll(), timeout=2)

    async def ends(self) -> str:
        await asyncio.wait_for(self.engine._task, timeout=2)
        return self.engine.status.value

    @property
    def sent(self) -> list[int]:
        return self.accounts.forwarded_ids


async def _soon(awaitable):
    """Fail instead of hanging when the awaited thing never happens."""
    return await asyncio.wait_for(awaitable, timeout=2)


def _hang_on(job: Job, msg_id: int) -> tuple[asyncio.Event, asyncio.Event]:
    """Make the send of *msg_id* wait; returns (send has begun, let it finish)."""
    begun, release = asyncio.Event(), asyncio.Event()

    async def forward(entity, forwarded_id, source):
        if forwarded_id == msg_id:
            begun.set()
            await release.wait()

    job.accounts.dest.forward_messages.side_effect = forward
    return begun, release


async def test_a_job_waiting_at_its_daily_cap_does_not_hold_a_slot():
    slots = asyncio.Semaphore(1)
    waiting = await Job(slots, count=2).start()
    await waiting.reaches("daily_cap")  # one sent; now waiting for tomorrow

    other = await Job(slots, count=1).start()
    status = await other.ends()
    await waiting.engine.stop()

    assert status == "completed"
    assert other.sent == [1]
    assert slots._value == 1


async def test_a_paused_job_does_not_hold_a_slot_and_takes_one_again_to_continue(monkeypatch):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "100")
    slots = asyncio.Semaphore(1)
    paused = Job(slots, count=2)
    begun, release = _hang_on(paused, 1)
    await paused.start()
    await _soon(begun.wait())
    paused.engine.pause()
    release.set()
    await paused.reaches("job_paused")

    other = await Job(slots, count=1).start()
    other_status = await other.ends()
    paused.engine.resume()
    paused_status = await paused.ends()

    assert (other_status, paused_status) == ("completed", "completed")
    assert paused.sent == [1, 2]
    assert slots._value == 1


async def test_a_resumed_job_waits_for_a_free_slot(monkeypatch):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "100")
    slots = asyncio.Semaphore(1)
    paused = Job(slots, count=2)
    begun, release = _hang_on(paused, 1)
    await paused.start()
    await _soon(begun.wait())
    paused.engine.pause()
    release.set()
    await paused.reaches("job_paused")
    busy = Job(slots, count=1)
    busy_begun, busy_release = _hang_on(busy, 1)
    await busy.start()
    await _soon(busy_begun.wait())  # the only slot is taken

    paused.engine.resume()
    await asyncio.sleep(0.05)
    sent_while_queued = list(paused.sent)
    busy_release.set()
    await busy.ends()
    await paused.ends()

    assert sent_while_queued == [1]
    assert paused.sent == [1, 2]
    assert slots._value == 1


async def test_cancelling_a_job_that_is_queued_to_continue_gives_back_no_slot_it_does_not_hold(monkeypatch):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "100")
    slots = asyncio.Semaphore(1)
    paused = Job(slots, count=2)
    begun, release = _hang_on(paused, 1)
    await paused.start()
    await _soon(begun.wait())
    paused.engine.pause()
    release.set()
    await paused.reaches("job_paused")
    busy = Job(slots, count=1)
    busy_begun, busy_release = _hang_on(busy, 1)
    await busy.start()
    await _soon(busy_begun.wait())
    paused.engine.resume()
    await asyncio.sleep(0.02)  # queued for the slot that `busy` holds

    paused.engine.cancel()
    status = await paused.ends()
    value_while_busy_runs = slots._value
    busy_release.set()
    await busy.ends()

    assert status == "cancelled"
    assert value_while_busy_runs == 0
    assert slots._value == 1


async def test_a_job_auto_paused_after_repeated_flood_waits_does_not_hold_a_slot(monkeypatch):
    from telethon import errors

    monkeypatch.setenv("DAILY_MESSAGE_CAP", "100")
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")  # do not sleep through the (pretend) waits
    slots = asyncio.Semaphore(1)
    throttled = Job(slots, count=1)
    flood = errors.FloodWaitError(request=None, capture=30)
    throttled.accounts.dest.forward_messages.side_effect = [flood, flood, None]
    await throttled.start()
    await throttled.reaches("auto_paused")  # waits for the user to resume

    other = await Job(slots, count=1).start()
    other_status = await other.ends()
    throttled.engine.resume()
    throttled_status = await throttled.ends()

    assert (other_status, throttled_status) == ("completed", "completed")
    assert slots._value == 1


async def test_pausing_again_while_queued_for_a_slot_keeps_the_job_paused(monkeypatch):
    monkeypatch.setenv("DAILY_MESSAGE_CAP", "100")
    slots = asyncio.Semaphore(1)
    paused = Job(slots, count=2)
    begun, release = _hang_on(paused, 1)
    await paused.start()
    await _soon(begun.wait())
    paused.engine.pause()
    release.set()
    await paused.reaches("job_paused")
    busy = Job(slots, count=1)
    busy_begun, busy_release = _hang_on(busy, 1)
    await busy.start()
    await _soon(busy_begun.wait())
    paused.engine.resume()
    await asyncio.sleep(0.02)  # queued for the slot that `busy` holds

    paused.engine.pause()  # the user changes their mind
    busy_release.set()
    await busy.ends()
    await asyncio.sleep(0.05)
    sent_while_paused, status_while_paused, free_slots = list(paused.sent), paused.engine.status.value, slots._value
    paused.engine.resume()
    final = await paused.ends()

    assert (sent_while_paused, status_while_paused) == ([1], "paused")
    assert free_slots == 1  # the paused job is not sitting on the slot it was queued for
    assert (final, paused.sent) == ("completed", [1, 2])
    assert slots._value == 1
