"""The history lists a user's own earlier transfers and can run them again.

Running one again is how new messages follow, and how failed ones are
retried: the job has the same settings and skips what was transferred.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from telethon import errors
from telethon.tl import types

from app.rate_limiter import RateLimiter
from app.routes.auth import limiter

from .conftest import TEST_SERVER_SECRET
from .engine_harness import SOURCE_CHAT_ID, FakeAccounts, message
from .hosted_server import Server, hosted_application


@pytest.fixture(autouse=True)
def hosted(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    limiter.enabled = False
    yield
    limiter.enabled = True


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    monkeypatch.setattr(RateLimiter, "acquire", AsyncMock())
    monkeypatch.setattr(RateLimiter, "batch_cooldown", AsyncMock(return_value=False))


def _accounts() -> FakeAccounts:
    accounts = FakeAccounts([message(i, f"m{i}") for i in (1, 2, 3)])
    source = types.Channel(id=SOURCE_CHAT_ID, title="Club", photo=None, date=None, megagroup=True)

    async def iter_dialogs(*args, **kwargs):
        yield type("Dialog", (), dict(id=SOURCE_CHAT_ID, title="Club", entity=source, unread_count=0, date=None))

    accounts.source.iter_dialogs = iter_dialogs
    return accounts


def _refuse(accounts: FakeAccounts, *msg_ids: int) -> None:
    async def forward(entity, msg_id, source):
        if msg_id in msg_ids:
            raise errors.MediaCaptionTooLongError(request=None)

    accounts.dest.forward_messages = AsyncMock(side_effect=forward)


async def _history(server: Server, page: int = 1) -> dict:
    return (await server.http.get("/api/transfer/history", params={"page": page})).json()


async def _run_job(server: Server) -> str:
    job_id = await server.start_job()
    await server.ctx.engine.wait()
    return job_id


async def test_a_finished_transfer_is_listed_with_its_outcome():
    accounts = _accounts()
    _refuse(accounts, 2)
    async with Server(hosted_application(), accounts) as server:
        job_id = await _run_job(server)
        history = await _history(server)

    [job] = history["jobs"]
    assert (job["id"], job["source_chat_id"], job["source_account"]) == (job_id, SOURCE_CHAT_ID, "account_a")
    assert (job["status"], job["transferred_count"], job["skipped_count"]) == ("completed", 2, 1)
    assert (history["total"], history["has_more"]) == (1, False)


async def test_a_transfer_cut_short_by_a_restart_shows_what_it_did():
    """It never got to write its own counters."""
    application, accounts = hosted_application(), _accounts()
    reached = asyncio.Event()

    async def forward(entity, msg_id, source):
        if msg_id == 2:
            raise errors.MediaCaptionTooLongError(request=None)
        if msg_id == 3:
            reached.set()
            await asyncio.Event().wait()

    accounts.dest.forward_messages = AsyncMock(side_effect=forward)
    async with Server(application, accounts) as server:
        await server.start_job()
        await asyncio.wait_for(reached.wait(), timeout=2)
        cookie = server.cookie

    async with Server(application, _accounts(), cookie) as server:
        [interrupted] = (await _history(server))["jobs"]
        await server.http.post(f"/api/transfer/interrupted/{interrupted['id']}/discard")
        [discarded] = (await _history(server))["jobs"]

    for job, status in ((interrupted, "interrupted"), (discarded, "cancelled")):
        assert job["status"] == status
        assert (job["total_messages"], job["transferred_count"], job["skipped_count"]) == (3, 1, 1)


async def test_messages_that_could_not_be_sent_are_listed_with_the_reason():
    accounts = _accounts()
    _refuse(accounts, 1, 3)
    async with Server(hosted_application(), accounts) as server:
        job_id = await _run_job(server)
        unsent = (await server.http.get(f"/api/transfer/history/{job_id}/unsent")).json()

    assert unsent == {
        "messages": [
            {"message_id": 1, "status": "skipped", "reason": "Caption too long"},
            {"message_id": 3, "status": "skipped", "reason": "Caption too long"},
        ],
        "has_more": False,
    }


async def test_repeating_a_transfer_sends_what_is_new_and_what_failed():
    accounts = _accounts()
    _refuse(accounts, 2)
    async with Server(hosted_application(), accounts) as server:
        job_id = await _run_job(server)
        accounts.messages.append(message(4, "new"))
        _refuse(accounts)  # nothing any more

        resp = await server.http.post(f"/api/transfer/history/{job_id}/repeat")
        await server.ctx.engine.wait()

    assert resp.status_code == 200
    assert accounts.forwarded_ids == [2, 4]


async def test_repeating_a_whole_queue_starts_a_queue():
    accounts = _accounts()
    async with Server(hosted_application(), accounts) as server:
        await server.http.post("/api/transfer/batches", json={"source_chat_ids": [SOURCE_CHAT_ID]})
        await asyncio.wait({server.ctx.queue._task})
        first = await _history(server)
        accounts.messages.append(message(4, "new"))

        job_id = first["jobs"][0]["id"]
        resp = await server.http.post(f"/api/transfer/history/{job_id}/repeat", params={"whole_batch": True})
        await asyncio.wait({server.ctx.queue._task})
        again = await _history(server)

    assert resp.json()["batch_id"] not in (None, first["jobs"][0]["batch_id"])
    assert accounts.forwarded_ids == [1, 2, 3, 4]
    assert [job["transferred_count"] for job in again["jobs"]] == [1, 3]


async def test_a_transfer_is_not_repeated_with_other_telegram_accounts():
    accounts = _accounts()
    async with Server(hosted_application(), accounts) as server:
        job_id = await _run_job(server)
        accounts.account_ids["account_b"] = 999
        resp = await server.http.post(f"/api/transfer/history/{job_id}/repeat")

    assert resp.status_code == 409


async def test_nobody_sees_the_transfers_of_someone_else():
    application = hosted_application()
    async with Server(application, _accounts()) as server:
        job_id = await _run_job(server)

    async with Server(application, _accounts()) as stranger:  # a new visitor: another user
        history = await _history(stranger)
        answers = [
            await stranger.http.get(f"/api/transfer/history/{job_id}/unsent"),
            await stranger.http.get(f"/api/transfer/history/{job_id}/export"),
            await stranger.http.post(f"/api/transfer/history/{job_id}/repeat"),
        ]

    assert history == {"jobs": [], "page": 1, "total": 0, "has_more": False}
    assert [resp.status_code for resp in answers] == [404, 404, 404]


async def test_the_export_lists_every_message_and_its_outcome():
    accounts = _accounts()
    _refuse(accounts, 2)
    async with Server(hosted_application(), accounts) as server:
        job_id = await _run_job(server)
        exported = (await server.http.get(f"/api/transfer/history/{job_id}/export", params={"fmt": "json"})).json()

    assert [(row["source_msg_id"], row["status"]) for row in exported] == [(1, "done"), (2, "skipped"), (3, "done")]
