"""Live forwarding: what happens to a message when Telegram rate-limits it."""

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
