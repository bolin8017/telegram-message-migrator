"""Live forwarding: what happens when Telegram rate-limits a message, and when the connection is lost."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon import errors

from app.live_forwarder import LiveForwarder
from app.rate_limiter import RateLimiter

from .engine_harness import message


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")

    async def acquire(self, op="forward"):
        return None

    monkeypatch.setattr(RateLimiter, "acquire", acquire)


def _forwarder() -> tuple[LiveForwarder, list[tuple[str, dict]], MagicMock]:
    forwarder = LiveForwarder(session_manager=MagicMock())
    forwarder.active = True
    forwarder.mode = "forward"
    forwarder.dest_entity = "dest"
    forwarder.source_entity_b = "source"
    events: list[tuple[str, dict]] = []
    forwarder._broadcast_sync = lambda kind, data: events.append((kind, dict(data)))
    dest = MagicMock()
    dest.forward_messages = AsyncMock()
    return forwarder, events, dest


def _event(msg_id: int = 1) -> MagicMock:
    event = MagicMock()
    event.message = message(msg_id, "hello")
    return event


async def test_a_rate_limited_message_is_forwarded_after_the_wait():
    forwarder, events, dest = _forwarder()
    dest.forward_messages.side_effect = [errors.FloodWaitError(request=None, capture=30), None]

    await forwarder._handle_message(_event(), dest)

    assert dest.forward_messages.await_count == 2
    assert forwarder.stats == {"forwarded": 1, "failed": 0, "skipped": 0}
    assert events == [
        ("live_rate_limited", {"wait_seconds": 30}),
        ("live_message", {"message_id": 1, "status": "done"}),
    ]


async def test_a_message_that_stays_rate_limited_is_reported_as_failed():
    forwarder, events, dest = _forwarder()
    dest.forward_messages.side_effect = errors.FloodWaitError(request=None, capture=30)

    await forwarder._handle_message(_event(), dest)

    assert forwarder.stats == {"forwarded": 0, "failed": 1, "skipped": 0}
    assert events[-1] == ("live_error", {"message_id": 1, "error": "Rate limited by Telegram", "fatal": False})
    assert forwarder.active is True


async def test_stopping_during_the_wait_drops_the_pending_message(monkeypatch):
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "1")
    forwarder, _events, dest = _forwarder()
    forwarder._session_manager.get_client = MagicMock(return_value=MagicMock())
    dest.forward_messages.side_effect = [errors.FloodWaitError(request=None, capture=600), None]
    handling = asyncio.create_task(forwarder._handle_message(_event(), dest))
    await asyncio.sleep(0.05)

    await forwarder.stop()

    await asyncio.wait_for(handling, timeout=1.0)
    assert dest.forward_messages.await_count == 1
    assert forwarder.stats["forwarded"] == 0


# ── A lost connection ─────────────────────────────────────────────────


def _account(*, attempts_that_fail: int = 0) -> MagicMock:
    """An account whose connection is lost when the test sets ``online`` to False."""
    client = MagicMock()
    client.online = True
    client.is_connected = MagicMock(side_effect=lambda: client.online)
    failures = [ConnectionError("network is down")] * attempts_that_fail

    async def connect():
        if failures:
            raise failures.pop()
        client.online = True

    client.connect = AsyncMock(side_effect=connect)
    client.disconnect = AsyncMock()
    client.catch_up = AsyncMock()
    client.get_me = AsyncMock(return_value="me")

    def register(handler):
        client.handler = handler
        return handler

    client.on = MagicMock(return_value=register)
    return client


async def _wait_until(condition) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


@pytest.fixture
async def running(monkeypatch):
    """A started forwarder and its two accounts; the source account needs three attempts to reconnect."""
    monkeypatch.setattr("app.live_forwarder._CONNECTION_CHECK_INTERVAL", 0.005)
    monkeypatch.setattr("app.live_forwarder.resolve_chat", AsyncMock(return_value="chat"))
    source, dest = _account(attempts_that_fail=2), _account()
    sessions = MagicMock()
    sessions.get_client = lambda account: source if account == "account_a" else dest
    forwarder = LiveForwarder(session_manager=sessions)
    await forwarder.start(source_chat_id=1, mode="copy")
    yield forwarder, source, dest
    await forwarder.stop()


async def test_a_lost_connection_is_restored_and_missed_messages_are_fetched(running):
    _forwarder, source, dest = running
    source.online = dest.online = False

    await _wait_until(lambda: source.catch_up.await_count)

    assert source.online and dest.online
    assert source.connect.await_count == 3
    source.catch_up.assert_awaited_once()


async def test_an_error_from_telegram_while_reconnecting_is_not_the_end(running):
    _forwarder, source, _dest = running
    answers = [errors.InterdcCallErrorError(request=None, capture=2), errors.FloodWaitError(request=None, capture=3)]

    async def connect():
        if answers:
            raise answers.pop()
        source.online = True

    source.connect.side_effect = connect
    source.online = False

    await _wait_until(lambda: source.catch_up.await_count)
    source.online = False  # and the next outage is noticed, too
    await _wait_until(lambda: source.catch_up.await_count == 2)


async def test_missed_messages_are_fetched_even_if_asking_for_them_fails_first(running):
    _forwarder, source, _dest = running
    source.catch_up.side_effect = [ConnectionError("lost again"), None]
    source.online = False

    await _wait_until(lambda: source.catch_up.await_count == 2)


async def test_an_account_that_was_logged_out_ends_forwarding_with_a_reason(running):
    forwarder, source, _dest = running
    events = []
    forwarder._broadcast_sync = lambda kind, data: events.append((kind, dict(data)))
    source.connect.side_effect = errors.AuthKeyUnregisteredError(request=None)
    source.online = False

    await _wait_until(lambda: not forwarder.active)

    assert events[0] == ("live_error", {"error": "Auth key expired — re-login required", "fatal": True})
    assert events[1][0] == "live_stopped"


async def test_a_destination_that_stays_away_does_not_keep_the_source_offline(running):
    _forwarder, source, dest = running
    dest.connect.side_effect = ConnectionError("data centre unreachable")
    source.online = dest.online = False

    await _wait_until(lambda: source.catch_up.await_count)

    assert source.online and not dest.online


async def test_messages_that_wait_their_turn_survive_a_disconnect(running):
    """Telethon cancels the event handlers of a client that is disconnected."""
    forwarder, source, _dest = running
    sent, go_on = [], asyncio.Event()

    async def send(dest_client, msg):
        await go_on.wait()
        sent.append(msg.id)

    forwarder._send = send
    handlers = [asyncio.create_task(source.handler(_event(msg_id))) for msg_id in (1, 2, 3)]
    await asyncio.sleep(0.01)
    for handler in handlers:
        handler.cancel()
    go_on.set()

    await _wait_until(lambda: forwarder.stats["forwarded"] == 3)
    assert sent == [1, 2, 3]


async def test_a_message_that_breaks_this_program_does_not_hold_back_the_next(running):
    forwarder, source, _dest = running
    handled = []

    async def handle(event, dest_client):
        if event.message.id == 1:
            raise RuntimeError("a bug")
        handled.append(event.message.id)

    forwarder._handle_message = handle
    for msg_id in (1, 2):
        await source.handler(_event(msg_id))

    await _wait_until(lambda: handled == [2])
    assert forwarder.stats["failed"] == 1


async def test_messages_that_wait_their_turn_are_dropped_when_forwarding_stops(running):
    forwarder, source, _dest = running
    sent, go_on = [], asyncio.Event()

    async def send(dest_client, msg):
        await go_on.wait()
        sent.append(msg.id)

    forwarder._send = send
    for msg_id in (1, 2):
        await source.handler(_event(msg_id))
    await asyncio.sleep(0.01)

    await forwarder.stop()
    go_on.set()
    await asyncio.wait_for(forwarder._forward_task, timeout=1)

    assert sent == [1]


async def test_nothing_is_connected_while_the_connection_holds(running):
    _forwarder, source, dest = running

    await asyncio.sleep(0.05)

    source.connect.assert_not_awaited()
    dest.connect.assert_not_awaited()


async def test_a_stopped_forwarder_does_not_reconnect(running):
    forwarder, source, _dest = running
    await forwarder.stop()
    source.online = False

    await asyncio.sleep(0.05)

    source.connect.assert_not_awaited()
