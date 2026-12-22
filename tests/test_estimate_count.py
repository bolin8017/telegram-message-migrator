"""The transfer estimate must stay cheap however long the chat is.

It is requested every time the user picks a chat or changes the date range,
so it reads forward from the end of the range, stops at its start, and gives
up after a bounded number of messages, saying so.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from telethon.helpers import TotalList

from app.routes import chats, live, transfer

from .conftest import TEST_API_HASH, TEST_API_ID
from .engine_harness import FakeAccounts, message

CHAT = 1000


@pytest.fixture
def history_app(monkeypatch):
    """Single-user app whose account A has *messages* in its chat."""
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    def build(messages):
        accounts = FakeAccounts(messages)
        total = TotalList()  # what Telethon returns for limit=0: no messages, but their number
        total.total = len(messages)
        accounts.source.get_messages = AsyncMock(return_value=total)
        scanned: list[int] = []
        original = accounts.source.iter_messages

        async def recording(chat, **kwargs):
            async for msg in original(chat, **kwargs):
                scanned.append(msg.id)
                yield msg

        accounts.source.iter_messages = recording
        sm = MagicMock()
        sm.is_authorized = AsyncMock(return_value=True)
        sm.get_client = MagicMock(return_value=accounts.source)
        application = FastAPI()
        for router in (transfer, chats, live):
            application.include_router(router.router)
        application.state.session_manager = sm
        application.state.engine = MagicMock()
        application.state.live_forwarder = MagicMock()
        return application, accounts, scanned

    return build


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


def _daily(count: int) -> list:
    """One message per day, message 1 being the oldest."""
    start = datetime(2020, 1, 1, 12, tzinfo=UTC)
    return [message(i, f"m{i}", date=start + timedelta(days=i)) for i in range(1, count + 1)]


async def test_estimate_without_dates_uses_the_chat_total_and_reads_nothing(history_app):
    application, _accounts, scanned = history_app(_daily(50))

    async with _http(application) as http:
        resp = await http.get("/api/transfer/estimate-count", params={"source_chat_id": CHAT})

    body = resp.json()
    assert (body["count"], body["total"], body["capped"]) == (50, 50, False)
    assert scanned == []


async def test_estimate_for_a_recent_range_does_not_read_the_older_history(history_app):
    msgs = _daily(400)  # 2020-01-02 .. 2021-02-04
    application, _accounts, scanned = history_app(msgs)
    recent = msgs[-10].date

    async with _http(application) as http:
        resp = await http.get(
            "/api/transfer/estimate-count",
            params={"source_chat_id": CHAT, "date_from": recent.replace(hour=0).isoformat()},
        )

    assert resp.json()["count"] == 10
    assert resp.json()["capped"] is False
    assert len(scanned) <= 11  # the range plus the one message that showed it had ended


async def test_estimate_counts_only_the_selected_days(history_app):
    msgs = _daily(30)
    application, _accounts, _scanned = history_app(msgs)

    async with _http(application) as http:
        resp = await http.get(
            "/api/transfer/estimate-count",
            params={
                "source_chat_id": CHAT,
                "date_from": msgs[9].date.replace(hour=0, minute=0).isoformat(),
                "date_to": msgs[19].date.replace(hour=23, minute=59, second=59).isoformat(),
            },
        )

    assert resp.json()["count"] == 11


async def test_estimate_gives_up_after_a_bounded_read_and_says_so(history_app, monkeypatch):
    monkeypatch.setattr(transfer, "_ESTIMATE_SCAN_LIMIT", 25)
    msgs = _daily(400)
    application, accounts, scanned = history_app(msgs)

    async with _http(application) as http:
        resp = await http.get(
            "/api/transfer/estimate-count",
            params={"source_chat_id": CHAT, "date_from": msgs[0].date.replace(hour=0).isoformat()},
        )

    body = resp.json()
    assert (body["count"], body["total"], body["capped"]) == (25, 400, True)
    assert len(scanned) == 25
    assert accounts.reads[-1]["limit"] == 25


async def test_estimate_does_not_read_in_reverse(history_app):
    msgs = _daily(20)
    application, accounts, _scanned = history_app(msgs)

    async with _http(application) as http:
        await http.get(
            "/api/transfer/estimate-count",
            params={"source_chat_id": CHAT, "date_from": msgs[5].date.isoformat()},
        )

    assert all(not read.get("reverse") for read in accounts.reads)


@pytest.mark.parametrize(
    "path",
    [
        f"/api/transfer/estimate-count?source_chat_id={CHAT}&date_from=not-a-date",
        f"/api/chats/account_a/{CHAT}/messages?date_from=31-12-2026",
    ],
)
async def test_a_malformed_date_is_a_validation_error_not_a_crash(history_app, path):
    application, _accounts, _scanned = history_app(_daily(3))

    async with _http(application) as http:
        resp = await http.get(path)

    assert resp.status_code == 422


async def test_chat_info_for_an_unknown_chat_is_not_found(history_app):
    application, accounts, _scanned = history_app(_daily(3))
    accounts.source.get_entity = AsyncMock(side_effect=ValueError("Cannot find any entity"))

    async with _http(application) as http:
        resp = await http.get(f"/api/chats/account_a/{CHAT}/info")

    assert resp.status_code == 404


async def test_message_list_with_a_date_range_returns_only_that_range(history_app):
    msgs = _daily(30)
    application, _accounts, _scanned = history_app(msgs)

    async with _http(application) as http:
        resp = await http.get(
            f"/api/chats/account_a/{CHAT}/messages",
            params={
                "date_from": msgs[9].date.replace(hour=0, minute=0).isoformat(),
                "date_to": msgs[11].date.replace(hour=23, minute=59, second=59).isoformat(),
            },
        )

    assert [m["id"] for m in resp.json()["messages"]] == [12, 11, 10]


async def test_estimate_reports_the_pace_a_transfer_will_run_at(history_app):
    application, _accounts, _scanned = history_app(_daily(50))

    async with _http(application) as http:
        resp = await http.get("/api/transfer/estimate-count", params={"source_chat_id": CHAT})

    pace = resp.json()["pace"]
    assert pace["daily_cap"] == 1500
    assert pace["seconds_per_message"] == {"forward": 4.5, "copy": 4.95}
    assert pace["session_days"] is None  # single-user: no session to expire
    assert pace["max_messages"] is None  # single-user: no limit per job


def test_pace_tells_a_hosted_user_how_long_an_unused_session_lasts(monkeypatch):
    from app.routes.transfer import _pace

    monkeypatch.setenv("SINGLE_USER_MODE", "false")

    assert _pace()["session_days"] == 7


def test_pace_carries_the_per_job_limit_of_a_hosted_instance(monkeypatch):
    from app.routes.transfer import _pace

    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("MAX_MESSAGES_PER_JOB", "50000")

    assert _pace()["max_messages"] == 50000
