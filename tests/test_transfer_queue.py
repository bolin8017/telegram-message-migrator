"""A queue transfers several chats one after another, as one piece of work.

| What happens                        | The chat in hand | The chats after it              |
|-------------------------------------|------------------|---------------------------------|
| it completes, fails, or is skipped  | recorded         | go on                           |
| the queue is cancelled              | cancelled        | cancelled                       |
| an account stops working            | interrupted      | interrupted, continued together |
| the server fails (its database)     | interrupted      | interrupted, continued together |
| the server restarts                 | interrupted      | interrupted, continued together |
"""

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from telethon import errors
from telethon.tl import types

from app import transfer_engine, transfer_queue
from app.rate_limiter import RateLimiter
from app.routes.auth import limiter

from .conftest import TEST_SERVER_SECRET
from .engine_harness import FakeAccounts, message
from .hosted_server import Server, hosted_application

CHATS = {10: "Family", 20: "Work", 30: "Club"}
OWN_ID = 111  # account A's Telegram id in FakeAccounts


@pytest.fixture(autouse=True)
def hosted(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    limiter.enabled = False
    yield tmp_path / "test.db"
    limiter.enabled = True


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", AsyncMock())
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


class Accounts(FakeAccounts):
    """Account A is in several chats of two messages each; message ids are chat id + 1, 2."""

    def __init__(self, chats: dict[int, str] = CHATS) -> None:
        super().__init__([])
        self.titles = dict(chats)
        self.source.iter_dialogs = self._dialogs
        self.source.get_entity = AsyncMock(side_effect=self._entity)
        self.source.iter_messages = self._chat_history

    async def _dialogs(self, *args, **kwargs):
        for chat_id, title in self.titles.items():
            yield SimpleNamespace(
                id=chat_id, title=title, unread_count=0, date=None, entity=await self._entity(chat_id)
            )

    async def _entity(self, chat_id):
        if chat_id not in self.titles:
            raise ValueError("unknown chat")
        return types.Channel(id=chat_id, title=self.titles[chat_id], photo=None, date=None, megagroup=True)

    def _chat_history(self, chat, **kwargs):
        return self._history([message(chat.id + n, f"{chat.title} {n}") for n in (1, 2)], chat, **kwargs)

    def stuck_on(self, msg_id: int) -> asyncio.Event:
        """Make the send of *msg_id* hang; the returned event is set once it has begun."""
        reached = asyncio.Event()

        async def forward(entity, forwarded_id, source):
            if forwarded_id == msg_id:
                reached.set()
                await asyncio.Event().wait()

        self.dest.forward_messages = AsyncMock(side_effect=forward)
        return reached

    def failing_on(self, msg_id: int, error: Exception) -> None:
        async def forward(entity, forwarded_id, source):
            if forwarded_id == msg_id:
                raise error

        self.dest.forward_messages = AsyncMock(side_effect=forward)


async def _create(server: Server, chat_ids=(10, 20, 30), **settings):
    return await server.http.post("/api/transfer/batches", json={"source_chat_ids": list(chat_ids), **settings})


async def _snapshot(server: Server) -> dict:
    return (await server.http.get("/api/transfer/queue")).json()


async def _finished(server: Server) -> dict:
    await asyncio.wait_for(server.ctx.queue._task, timeout=5)
    return await _snapshot(server)


def _statuses(snapshot: dict) -> list[tuple[int, str]]:
    return [(chat["chat_id"], chat["status"]) for chat in snapshot["chats"]]


async def _rows(db_path, columns: str) -> list[tuple]:
    async with aiosqlite.connect(db_path) as db:
        cursor = await db.execute(f"SELECT {columns} FROM transfers ORDER BY created_at, batch_position")
        return [tuple(row) for row in await cursor.fetchall()]


# ── One after another ─────────────────────────────────────────────────


async def test_chats_are_transferred_in_the_order_given():
    accounts = Accounts()
    async with Server(hosted_application(), accounts) as server:
        created = await _create(server, [30, 10, 20, 10])  # one of them twice
        snapshot = await _finished(server)

    assert created.status_code == 200
    assert accounts.forwarded_ids == [31, 32, 11, 12, 21, 22]
    assert _statuses(snapshot) == [(30, "completed"), (10, "completed"), (20, "completed")]
    assert [chat["title"] for chat in snapshot["chats"]] == ["Club", "Family", "Work"]
    assert [chat["transferred_count"] for chat in snapshot["chats"]] == [2, 2, 2]
    assert snapshot["is_running"] is False


async def test_the_pace_carries_over_from_one_chat_to_the_next():
    """Many short chats must not be sent faster than one long one."""
    accounts = Accounts()
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        await _finished(server)
        limiter_of_the_job = server.ctx.engine.rate_limiter

    assert limiter_of_the_job._batch_counter == 6
    assert len(limiter_of_the_job._sent_at) == 6


async def test_the_snapshot_shows_the_chat_in_hand():
    accounts = Accounts()
    reached = accounts.stuck_on(22)
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        await asyncio.wait_for(reached.wait(), timeout=2)
        snapshot = await _snapshot(server)
        engine_status = (await server.http.get("/api/transfer/status")).json()

    assert _statuses(snapshot) == [(10, "completed"), (20, "running"), (30, "queued")]
    assert snapshot["current_job_id"] == snapshot["chats"][1]["job_id"] == engine_status["job_id"]
    assert snapshot["chats"][1]["transferred_count"] == 1
    assert engine_status["interrupted"] is None


async def test_a_chat_that_fails_does_not_stop_the_ones_after_it():
    accounts = Accounts()
    accounts.failing_on(21, errors.ChatWriteForbiddenError(request=None))
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        snapshot = await _finished(server)

    assert _statuses(snapshot) == [(10, "completed"), (20, "failed"), (30, "completed")]
    assert snapshot["chats"][1]["error"] == "Cannot write to destination chat"


# ── Starting ──────────────────────────────────────────────────────────


async def test_an_unknown_chat_starts_nothing(hosted):
    async with Server(hosted_application(), Accounts()) as server:
        resp = await _create(server, [10, 99])
        running = server.ctx.queue.is_running

    assert resp.status_code == 404
    assert running is False
    assert await _rows(hosted, "id") == []


async def test_only_one_transfer_runs_at_a_time():
    accounts = Accounts()
    reached = accounts.stuck_on(11)
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        await asyncio.wait_for(reached.wait(), timeout=2)
        batch = await _create(server)
        job = await server.http.post("/api/transfer/jobs", json={"source_chat_id": 10})

    assert (batch.status_code, job.status_code) == (409, 409)


async def test_own_saved_messages_go_to_saved_messages(hosted):
    """Every other chat gets a new chat; for this one the other account already has the match."""
    accounts = Accounts({OWN_ID: "Me"})
    async with Server(hosted_application(), accounts) as server:
        await _create(server, [OWN_ID], target_type="new_chat")
        await _finished(server)

    assert await _rows(hosted, "target_type, status") == [("saved_messages", "completed")]


# ── Leaving chats out ─────────────────────────────────────────────────


async def test_cancelling_the_job_skips_to_the_next_chat():
    accounts = Accounts()
    accounts.failing_on(11, errors.FloodWaitError(request=None, capture=600))
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        while not server.ctx.engine.progress.is_rate_limited:
            await asyncio.sleep(0.005)
        await server.http.post("/api/transfer/jobs/cancel")
        snapshot = await _finished(server)

    assert _statuses(snapshot) == [(10, "cancelled"), (20, "completed"), (30, "completed")]


async def test_cancelling_the_queue_ends_everything(hosted):
    accounts = Accounts()
    accounts.failing_on(21, errors.FloodWaitError(request=None, capture=600))
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        while not server.ctx.engine.progress.is_rate_limited:
            await asyncio.sleep(0.005)
        await server.http.post("/api/transfer/queue/cancel")
        snapshot = await _finished(server)
        interrupted = await server.interrupted()

    assert _statuses(snapshot) == [(10, "completed"), (20, "cancelled"), (30, "cancelled")]
    assert await _rows(hosted, "status") == [("completed",), ("cancelled",), ("cancelled",)]
    assert interrupted is None


async def test_a_waiting_chat_can_be_taken_out():
    accounts = Accounts()
    accounts.failing_on(11, errors.FloodWaitError(request=None, capture=1))
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        while not server.ctx.engine.progress.is_rate_limited:
            await asyncio.sleep(0.005)
        [_, waiting, _] = (await _snapshot(server))["chats"]
        first = await server.http.delete(f"/api/transfer/queue/{waiting['job_id']}")
        second = await server.http.delete(f"/api/transfer/queue/{waiting['job_id']}")
        await server.http.post("/api/transfer/jobs/cancel")
        snapshot = await _finished(server)

    assert (first.status_code, second.status_code) == (200, 404)
    assert _statuses(snapshot) == [(10, "cancelled"), (20, "cancelled"), (30, "completed")]


# ── Cut short ─────────────────────────────────────────────────────────


async def test_after_a_restart_the_rest_of_the_queue_continues_together(hosted):
    application = hosted_application()
    accounts = Accounts()
    reached = accounts.stuck_on(22)
    async with Server(application, accounts) as server:
        await _create(server)
        await asyncio.wait_for(reached.wait(), timeout=2)
        cookie = server.cookie

    again = Accounts()
    async with Server(application, again, cookie) as server:
        offered = await server.interrupted()
        resp = await server.http.post(f"/api/transfer/interrupted/{offered['job_id']}/continue")
        snapshot = await _finished(server)
        after = await server.interrupted()

    assert offered["source_chat_id"] == 20
    assert offered["chats_left"] == 2
    assert resp.status_code == 200
    assert again.forwarded_ids == [22, 31, 32]  # 21 had arrived before the restart
    assert _statuses(snapshot) == [(20, "completed"), (30, "completed")]
    assert [chat["title"] for chat in snapshot["chats"]] == ["Work", "Club"]
    assert after is None


async def test_a_discarded_queue_is_not_offered_again(hosted):
    application = hosted_application()
    accounts = Accounts()
    reached = accounts.stuck_on(11)
    async with Server(application, accounts) as server:
        await _create(server)
        await asyncio.wait_for(reached.wait(), timeout=2)
        cookie = server.cookie

    async with Server(application, Accounts(), cookie) as server:
        offered = await server.interrupted()
        await server.http.post(f"/api/transfer/interrupted/{offered['job_id']}/discard")
        after = await server.interrupted()

    assert after is None
    assert await _rows(hosted, "status") == [("cancelled",)] * 3


async def test_an_account_that_stops_working_leaves_its_chat_and_the_rest_for_later():
    """Going on would fail every chat for the same reason."""
    accounts = Accounts()
    accounts.failing_on(22, errors.AuthKeyUnregisteredError(request=None))
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        snapshot = await _finished(server)
        offered = await server.interrupted()
        accounts.dest.forward_messages = AsyncMock(return_value=None)  # logged in again
        await server.http.post(f"/api/transfer/interrupted/{offered['job_id']}/continue")
        continued = await _finished(server)

    assert _statuses(snapshot) == [(10, "completed"), (20, "interrupted"), (30, "interrupted")]
    assert snapshot["stopped_reason"] == "Auth key expired — re-login required"
    assert snapshot["chats"][1]["error"] == "Auth key expired — re-login required"
    assert (offered["source_chat_id"], offered["chats_left"], offered["transferred_count"]) == (20, 2, 1)
    assert accounts.forwarded_ids == [22, 31, 32]
    assert _statuses(continued) == [(20, "completed"), (30, "completed")]


@pytest.mark.parametrize("fails_at", ["get_db", "record_message"])
async def test_a_database_that_fails_ends_the_queue_with_a_reason_and_keeps_the_rest(monkeypatch, fails_at):
    accounts = Accounts()
    async with Server(hosted_application(), accounts) as server:
        engine, works = server.ctx.engine, getattr(transfer_engine, fails_at)

        async def broken_for_the_second(*args, **kwargs):
            # status: the job is under way, not only being recorded
            if engine.config.source_chat_id == 20 and engine.status == "running":
                raise sqlite3.OperationalError("disk I/O error")
            return await works(*args, **kwargs)

        monkeypatch.setattr(transfer_engine, fails_at, broken_for_the_second)
        await _create(server)
        snapshot = await _finished(server)
        offered = await server.interrupted()

    assert _statuses(snapshot) == [(10, "completed"), (20, "interrupted"), (30, "interrupted")]
    assert (snapshot["is_running"], snapshot["stopped_reason"]) == (False, "Unexpected error")
    assert (offered["source_chat_id"], offered["chats_left"]) == (20, 2)
    assert not {31, 32} & set(accounts.forwarded_ids)  # they could not have been recorded


async def test_another_user_cannot_see_or_continue_the_queue(hosted):
    application = hosted_application()
    accounts = Accounts()
    reached = accounts.stuck_on(11)
    async with Server(application, accounts) as server:
        await _create(server)
        await asyncio.wait_for(reached.wait(), timeout=2)
        job_id = (await _snapshot(server))["chats"][2]["job_id"]

    stranger = Accounts()
    async with Server(application, stranger) as server:  # a new visitor: another user
        snapshot = await _snapshot(server)
        removed = await server.http.delete(f"/api/transfer/queue/{job_id}")
        continued = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")
        discarded = await server.http.post(f"/api/transfer/interrupted/{job_id}/discard")

    assert snapshot["chats"] == []
    assert (removed.status_code, continued.status_code, discarded.status_code) == (404, 404, 404)
    assert stranger.forwarded_ids == []
    assert await _rows(hosted, "status") == [("interrupted",)] * 3


# ── Deleting one's data ───────────────────────────────────────────────


async def test_deleting_my_data_stops_the_queue_and_leaves_no_record(hosted):
    accounts = Accounts()
    accounts.failing_on(11, errors.FloodWaitError(request=None, capture=600))
    for step in ("disconnect_all", "delete_relay_group"):
        setattr(accounts.session_manager, step, AsyncMock())
    accounts.source.log_out = accounts.dest.log_out = AsyncMock()
    async with Server(hosted_application(), accounts) as server:
        await _create(server)
        while not server.ctx.engine.progress.is_rate_limited:
            await asyncio.sleep(0.005)
        resp = await server.http.delete("/api/user/data")
        await asyncio.sleep(0.05)
        running = server.ctx.is_busy

    assert resp.status_code == 200
    assert running is False
    assert await _rows(hosted, "status") == []


@pytest.mark.parametrize("earlier_queue", [False, True])
async def test_a_queue_that_is_only_being_started_can_be_stopped(hosted, monkeypatch, earlier_queue):
    accounts = Accounts()
    async with Server(hosted_application(), accounts) as server:
        if earlier_queue:
            await _create(server, [30])
            await _finished(server)
            accounts.dest.forward_messages.reset_mock()
        recording, go_on = asyncio.Event(), asyncio.Event()
        record = transfer_queue.create_transfer_batch

        async def slow_record(*args, **kwargs):
            recording.set()
            await go_on.wait()
            await record(*args, **kwargs)

        monkeypatch.setattr(transfer_queue, "create_transfer_batch", slow_record)
        creating = asyncio.create_task(_create(server, [10, 20]))
        await asyncio.wait_for(recording.wait(), timeout=2)
        stopping = asyncio.create_task(server.ctx.queue.stop())
        await asyncio.sleep(0.01)
        assert not stopping.done()  # whoever stops it deletes its records next
        go_on.set()
        await asyncio.wait_for(asyncio.gather(creating, stopping), timeout=2)

        assert server.ctx.queue.is_running is False
        assert accounts.forwarded_ids == []
        assert (await _rows(hosted, "status"))[-2:] == [("cancelled",)] * 2


# ── A single-user instance stopping ───────────────────────────────────


async def test_stopping_the_server_leaves_the_queue_to_be_continued(hosted, monkeypatch):
    """The connections are closed on the way out; that must not count as failed messages."""
    from fastapi import FastAPI

    from app.main import lifespan
    from app.models import TransferJobCreate
    from app.telegram_client import SessionManager
    from app.transfer_engine import TransferEngine
    from app.transfer_queue import QueuedChat, TransferQueue

    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setattr("app.config._settings", None)
    monkeypatch.setattr(SessionManager, "connect_all", AsyncMock())
    accounts = Accounts()
    reached = accounts.stuck_on(21)
    application = FastAPI()

    async with lifespan(application):
        engine = application.state.engine = TransferEngine(session_manager=accounts.session_manager)
        queue = application.state.transfer_queue = TransferQueue(engine, accounts.session_manager)
        await queue.start([QueuedChat(TransferJobCreate(source_chat_id=chat_id), "") for chat_id in CHATS])
        await asyncio.wait_for(reached.wait(), timeout=2)

    assert await _rows(hosted, "status") == [("completed",), ("running",), ("queued",)]
    async with lifespan(FastAPI()):
        assert await _rows(hosted, "status") == [("completed",), ("interrupted",), ("interrupted",)]
