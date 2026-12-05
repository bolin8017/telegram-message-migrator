"""Copy mode re-creates each kind of message faithfully, or skips it with a reason.

| Kind                                   | Copy mode does                                  |
|----------------------------------------|-------------------------------------------------|
| text                                   | sends the raw text with its formatting entities |
| text with a link preview               | sends the text; Telegram rebuilds the preview   |
| photo / document                       | downloads and re-uploads, raw text as caption   |
| location, venue, contact, dice, poll   | re-sends the media object                       |
| anything else, or a refused re-send    | skips that message with a reason                |

One message that cannot be copied never ends the job.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon import errors
from telethon.tl import types

from app.live_forwarder import LiveForwarder
from app.rate_limiter import RateLimiter

from .engine_harness import FakeAccounts, message, run_transfer


@pytest.fixture(autouse=True)
def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    async def acquire(self, op="forward"):
        return None

    async def batch_cooldown(self):
        self._batch_counter += 1
        return False

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    monkeypatch.setattr(RateLimiter, "batch_cooldown", batch_cooldown)


def _text(value: str) -> types.TextWithEntities:
    return types.TextWithEntities(value, [])


POLL = types.MessageMediaPoll(
    poll=types.Poll(id=1, question=_text("Lunch?"), answers=[types.PollAnswer(_text("Yes"), b"0")], hash=0),
    results=types.PollResults(),
)
LOCATION = types.MessageMediaGeo(geo=types.GeoPoint(long=121.5, lat=25.0, access_hash=1))
VENUE = types.MessageMediaVenue(
    geo=types.GeoPoint(long=121.5, lat=25.0, access_hash=1),
    title="Cafe",
    address="1 Main St",
    provider="",
    venue_id="",
    venue_type="",
)
CONTACT = types.MessageMediaContact(phone_number="15550001", first_name="Ada", last_name="L", vcard="", user_id=7)
DICE = types.MessageMediaDice(value=3, emoticon="\U0001f3b2")
GAME = types.MessageMediaGame(
    game=types.Game(id=1, access_hash=1, short_name="g", title="G", description="d", photo=types.PhotoEmpty(id=1))
)
LINK_PREVIEW = types.MessageMediaWebPage(
    webpage=types.WebPage(
        id=1,
        url="https://example.com",
        display_url="example.com",
        hash=0,
        photo=types.Photo(id=9, access_hash=9, file_reference=b"", date=None, sizes=[], dc_id=1),
    )
)


# ── Text ──────────────────────────────────────────────────────────────


async def test_formatted_text_is_copied_as_raw_text_plus_entities():
    bold = [types.MessageEntityBold(offset=6, length=5)]

    run = await run_transfer([message(1, "hello world", entities=bold)], mode="copy")

    call = run.accounts.dest.send_message.call_args
    assert call.args[1] == "hello world"
    assert call.kwargs["formatting_entities"] == bold


async def test_text_link_keeps_its_text_and_target():
    link = [types.MessageEntityTextUrl(offset=4, length=4, url="https://example.com")]

    run = await run_transfer([message(1, "see docs", entities=link)], mode="copy")

    call = run.accounts.dest.send_message.call_args
    assert call.args[1] == "see docs"
    assert call.kwargs["formatting_entities"] == link


async def test_link_preview_message_is_copied_as_text_not_as_a_photo():
    msg = message(1, "read https://example.com", media=LINK_PREVIEW)
    msg.download_media = AsyncMock(return_value="/tmp/preview.jpg")

    run = await run_transfer([msg], mode="copy")

    assert run.accounts.sent_texts == ["read https://example.com"]
    run.accounts.dest.send_file.assert_not_awaited()
    msg.download_media.assert_not_awaited()


# ── Media objects that can be re-sent ─────────────────────────────────


@pytest.mark.parametrize(
    ("media", "input_type"),
    [
        (LOCATION, types.InputMediaGeoPoint),
        (VENUE, types.InputMediaVenue),
        (CONTACT, types.InputMediaContact),
        (DICE, types.InputMediaDice),
        (POLL, types.InputMediaPoll),
    ],
    ids=["location", "venue", "contact", "dice", "poll"],
)
async def test_media_object_is_resent_without_downloading(media, input_type):
    msg = message(1, media=media)
    msg.download_media = AsyncMock(return_value=None)

    run = await run_transfer([msg], mode="copy")

    sent = run.accounts.dest.send_file.call_args.args[1]
    assert isinstance(sent, input_type)
    msg.download_media.assert_not_awaited()
    assert run.engine.progress.transferred_count == 1


async def test_refused_resend_skips_that_message_and_the_job_continues():
    accounts = FakeAccounts([message(1, "before"), message(2, media=POLL), message(3, "after")])
    accounts.dest.send_file.side_effect = errors.BadRequestError(request=None, message="QUIZ_CORRECT_ANSWERS_EMPTY")

    run = await run_transfer(accounts.messages, accounts=accounts, mode="copy")

    assert run.engine.status.value == "completed"
    assert run.accounts.sent_texts == ["before", "after"]
    assert run.engine.progress.skipped_count == 1
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Poll could not be copied"}]


# ── Kinds that cannot be copied ───────────────────────────────────────


async def test_uncopyable_message_is_skipped_with_a_reason_and_the_job_continues():
    run = await run_transfer([message(1, "before"), message(2, media=GAME), message(3, "after")], mode="copy")

    assert run.engine.status.value == "completed"
    assert run.accounts.sent_texts == ["before", "after"]
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Game cannot be copied"}]
    assert run.engine.progress.transferred_count == 2


async def test_forward_mode_is_unaffected_by_message_kind():
    run = await run_transfer([message(1, media=GAME), message(2, media=POLL)], mode="forward")

    assert run.accounts.forwarded_ids == [1, 2]


# ── Files ─────────────────────────────────────────────────────────────


async def test_file_caption_is_the_raw_text_with_entities():
    photo = types.MessageMediaPhoto(
        photo=types.Photo(id=5, access_hash=5, file_reference=b"", date=None, sizes=[], dc_id=1)
    )
    italic = [types.MessageEntityItalic(offset=0, length=4)]
    msg = message(1, "nice view", entities=italic, media=photo)
    msg.download_media = AsyncMock(return_value="/tmp/photo.jpg")

    run = await run_transfer([msg], mode="copy")

    call = run.accounts.dest.send_file.call_args
    assert call.args[1] == "/tmp/photo.jpg"
    assert call.kwargs["caption"] == "nice view"
    assert call.kwargs["formatting_entities"] == italic


async def test_file_that_cannot_be_downloaded_is_skipped_not_fatal():
    photo = types.MessageMediaPhoto(
        photo=types.Photo(id=5, access_hash=5, file_reference=b"", date=None, sizes=[], dc_id=1)
    )
    msg = message(1, media=photo)
    msg.download_media = AsyncMock(return_value=None)

    run = await run_transfer([msg, message(2, "after")], mode="copy")

    assert run.engine.status.value == "completed"
    assert run.accounts.sent_texts == ["after"]
    assert run.events_of("message_skipped") == [{"message_id": 1, "reason": "Photo could not be downloaded"}]


# ── Live forwarding ───────────────────────────────────────────────────


async def test_live_forwarder_skips_an_uncopyable_message_and_keeps_running():
    forwarder = LiveForwarder(session_manager=MagicMock())
    forwarder.active = True
    forwarder.mode = "copy"
    forwarder.dest_entity = "dest"
    events: list[tuple[str, dict]] = []
    forwarder._broadcast_sync = lambda kind, data: events.append((kind, data))
    event = MagicMock()
    event.message = message(1, media=GAME)

    await forwarder._handle_message(event, MagicMock())

    assert forwarder.active is True
    assert forwarder.stats == {"forwarded": 0, "failed": 0, "skipped": 1}
    assert events == [("live_message", {"message_id": 1, "status": "skipped", "reason": "Game cannot be copied"})]
