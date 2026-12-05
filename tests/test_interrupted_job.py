"""A job that a server restart cut short can be continued.

Startup marks every job that was still under way as interrupted. The
dashboard then offers to continue it: a new job with the same settings,
which skips what the first one recorded. Nothing runs again on its own.
"""

import asyncio
from unittest.mock import AsyncMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.rate_limiter import RateLimiter
from app.routes import setup as setup_routes
from app.routes import transfer
from app.routes.auth import limiter
from app.transfer_engine import TransferEngine

from .conftest import TEST_SERVER_SECRET
from .engine_harness import SOURCE_CHAT_ID, FakeAccounts, message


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
    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


def _application() -> FastAPI:
    application = FastAPI()
    application.include_router(transfer.router)
    application.include_router(setup_routes.router)
    return application


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="https://test")


class Server:
    """One run of the server process: startup, a logged-in visitor, shutdown."""

    def __init__(self, application: FastAPI, accounts: FakeAccounts, cookie: str | None = None):
        self.application = application
        self.accounts = accounts
        self.cookie = cookie
        self.http: AsyncClient | None = None
        self.ctx = None

    async def __aenter__(self) -> "Server":
        from app.main import lifespan

        self._lifespan = lifespan(self.application)
        await self._lifespan.__aenter__()
        self.http = _http(self.application)
        if self.cookie is None:
            await self.http.post("/api/setup/credentials", json={"api_id": 1, "api_hash": "h"})
            self.cookie = self.http.cookies.get("session_id")
        else:
            self.http.cookies.set("session_id", self.cookie)
            await self.http.get("/api/transfer/status")  # the session is rebuilt from its database row
        self.ctx = uc.get_context(self.cookie)
        # Stand in for the two logged-in Telegram accounts.
        self.accounts.session_manager.is_authorized = AsyncMock(return_value=True)
        self.ctx.session_manager = self.accounts.session_manager
        self.ctx.engine = TransferEngine(session_manager=self.accounts.session_manager)
        return self

    async def __aexit__(self, *exc) -> None:
        # What a stopping process does to a running job: its task is cancelled from outside.
        task = self.ctx.engine._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})
        await self.http.aclose()
        await self._lifespan.__aexit__(None, None, None)
        uc._contexts.clear()  # a new process starts with an empty registry

    async def start_job(self) -> str:
        resp = await self.http.post("/api/transfer/jobs", json={"source_chat_id": SOURCE_CHAT_ID, "mode": "forward"})
        assert resp.status_code == 200, resp.text
        return resp.json()["job_id"]

    async def interrupted(self) -> dict | None:
        return (await self.http.get("/api/transfer/status")).json()["interrupted"]


def _accounts(count: int = 5) -> FakeAccounts:
    return FakeAccounts([message(i, f"m{i}") for i in range(1, count + 1)])


def _stuck_on(accounts: FakeAccounts, msg_id: int) -> asyncio.Event:
    """Make the send of *msg_id* hang; the returned event is set once it has begun."""
    reached = asyncio.Event()

    async def forward(entity, forwarded_id, source):
        if forwarded_id == msg_id:
            reached.set()
            await asyncio.Event().wait()

    accounts.dest.forward_messages = AsyncMock(side_effect=forward)
    return reached


async def _interrupt_a_job(application: FastAPI, at: int = 3) -> tuple[str, str]:
    """Run a five-message job until message *at* is being sent, then stop the server."""
    accounts = _accounts()
    reached = _stuck_on(accounts, at)
    async with Server(application, accounts) as server:
        job_id = await server.start_job()
        await asyncio.wait_for(reached.wait(), timeout=2)
    return server.cookie, job_id


async def _status(db_path, job_id: str) -> str:
    async with aiosqlite.connect(db_path) as db:
        return (await (await db.execute("SELECT status FROM transfers WHERE id = ?", (job_id,))).fetchone())[0]


# ── After a restart ───────────────────────────────────────────────────


async def test_a_job_cut_short_by_a_restart_is_offered_and_continues_with_what_is_left(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application, at=3)

    accounts = _accounts()
    async with Server(application, accounts, cookie) as server:
        offered = await server.interrupted()
        resp = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")
        await server.ctx.engine._task
        after = await server.interrupted()

    assert offered["job_id"] == job_id
    assert (offered["transferred_count"], offered["total_messages"]) == (2, 5)
    assert resp.status_code == 200
    assert resp.json()["job_id"] not in ("", job_id)
    assert accounts.forwarded_ids == [3, 4, 5]
    assert after is None
    assert await _status(hosted, job_id) == "continued"


async def test_nothing_runs_again_until_the_user_asks(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application)

    accounts = _accounts()
    async with Server(application, accounts, cookie) as server:
        await server.interrupted()
        await asyncio.sleep(0.05)
        running = server.ctx.engine.is_running

    assert running is False
    assert accounts.forwarded_ids == []
    assert await _status(hosted, job_id) == "interrupted"


async def test_a_discarded_job_is_not_offered_again(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application)

    async with Server(application, _accounts(), cookie) as server:
        resp = await server.http.post(f"/api/transfer/interrupted/{job_id}/discard")
        after = await server.interrupted()

    assert resp.status_code == 200
    assert after is None
    assert await _status(hosted, job_id) == "cancelled"


async def test_a_job_that_finished_is_not_offered(hosted):
    application = _application()
    accounts = _accounts()
    async with Server(application, accounts) as server:
        await server.start_job()
        await server.ctx.engine._task
        cookie = server.cookie

    async with Server(application, _accounts(), cookie) as server:
        assert await server.interrupted() is None


# ── Who may continue what ─────────────────────────────────────────────


async def test_a_job_can_be_continued_only_once(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application)

    accounts = _accounts()
    async with Server(application, accounts, cookie) as server:
        first = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")
        await server.ctx.engine._task
        second = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")

    assert (first.status_code, second.status_code) == (200, 404)
    assert accounts.forwarded_ids == [3, 4, 5]


async def test_another_user_can_neither_see_nor_continue_the_job(hosted):
    application = _application()
    _, job_id = await _interrupt_a_job(application)

    stranger = _accounts()
    async with Server(application, stranger) as server:  # a new visitor: another user
        offered = await server.interrupted()
        continued = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")
        discarded = await server.http.post(f"/api/transfer/interrupted/{job_id}/discard")

    assert offered is None
    assert (continued.status_code, discarded.status_code) == (404, 404)
    assert stranger.forwarded_ids == []
    assert await _status(hosted, job_id) == "interrupted"


async def test_a_job_is_not_continued_with_different_telegram_accounts(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application)

    accounts = _accounts()
    accounts.account_ids = {"account_a": 111, "account_b": 999}  # another account in slot B now
    async with Server(application, accounts, cookie) as server:
        resp = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")

    assert resp.status_code == 409
    assert accounts.forwarded_ids == []
    assert await _status(hosted, job_id) == "interrupted"


async def test_a_job_is_not_continued_while_another_one_runs(hosted):
    application = _application()
    cookie, job_id = await _interrupt_a_job(application)

    accounts = _accounts()
    _stuck_on(accounts, 3)
    async with Server(application, accounts, cookie) as server:
        await server.start_job()
        resp = await server.http.post(f"/api/transfer/interrupted/{job_id}/continue")

    assert resp.status_code == 409
    assert await _status(hosted, job_id) == "interrupted"


# ── Single-user instances ─────────────────────────────────────────────


async def test_startup_marks_unfinished_jobs_interrupted_in_single_user_mode_too(hosted, monkeypatch):
    from app import database

    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setattr("app.config._settings", None)
    await database.init_db()
    async with aiosqlite.connect(hosted) as db:
        for job_id, status in (
            ("a", "running"),
            ("b", "paused"),
            ("c", "pending"),
            ("d", "completed"),
            ("e", "failed"),
        ):
            await db.execute(
                """INSERT INTO transfers (id, source_chat_id, status, created_at, updated_at)
                   VALUES (?, 1, ?, 'then', 'then')""",
                (job_id, status),
            )
        await db.commit()

    await database.init_db()

    assert [await _status(hosted, job_id) for job_id in "abcde"] == [
        "interrupted",
        "interrupted",
        "interrupted",
        "completed",
        "failed",
    ]
