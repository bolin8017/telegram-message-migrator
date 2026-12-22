"""Copy mode re-creates each kind of message faithfully, or skips it with a reason.

| Kind                                   | Copy mode does                                  |
|----------------------------------------|-------------------------------------------------|
| text                                   | sends the raw text with its formatting entities |
| text with a link preview               | sends the text; Telegram rebuilds the preview   |
| photo / document, single or album      | sends the file again by reference, or downloads |
|                                        | and uploads it; raw text as caption             |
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

from .engine_harness import FakeAccounts, message, run_transfer, start_engine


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


def _photo(photo_id: int = 5) -> types.MessageMediaPhoto:
    return types.MessageMediaPhoto(
        photo=types.Photo(id=photo_id, access_hash=5, file_reference=b"", date=None, sizes=[], dc_id=1)
    )


def _document(mime_type: str, *attributes, size: int = 100) -> types.MessageMediaDocument:
    return types.MessageMediaDocument(
        document=types.Document(
            id=1,
            access_hash=1,
            file_reference=b"",
            date=None,
            mime_type=mime_type,
            size=size,
            dc_id=1,
            attributes=list(attributes),
        )
    )


def _downloadable(msg, path: str | None = "/tmp/photo.jpg"):
    msg.download_media = AsyncMock(return_value=path)
    return msg


async def test_file_caption_is_the_raw_text_with_entities():
    italic = [types.MessageEntityItalic(offset=0, length=4)]

    run = await run_transfer([message(1, "nice view", entities=italic, media=_photo())], mode="copy")

    call = run.accounts.dest.send_file.call_args
    assert call.kwargs["caption"] == "nice view"
    assert call.kwargs["formatting_entities"] == italic


async def test_a_file_the_destination_can_see_is_sent_by_reference():
    """Telegram already has the file: nothing is downloaded or uploaded."""
    msg = _downloadable(message(1, media=_photo()))

    run = await run_transfer([msg], mode="copy")

    assert run.accounts.dest.send_file.call_args.args[1] is msg.media
    msg.download_media.assert_not_awaited()
    run.accounts.source.forward_messages.assert_not_awaited()


async def test_a_file_the_destination_cannot_see_is_sent_by_reference_from_the_relay_group():
    msg = _downloadable(message(1, media=_photo()))
    accounts = FakeAccounts([msg], dest_sees_source=False)

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.accounts.dest.send_file.call_args.args[1] is accounts.relay_messages[0].media
    msg.download_media.assert_not_awaited()
    accounts.session_manager.cleanup_relay_messages.assert_awaited()


async def test_history_hidden_from_the_destination_goes_through_the_relay_group():
    """A member who joined later may not see older messages of a supergroup."""
    msg = message(1, media=_photo())
    accounts = FakeAccounts([msg])
    seen = accounts.dest.iter_messages
    accounts.dest.iter_messages = lambda chat, **kwargs: (
        seen(chat, **kwargs) if str(chat).startswith("relay") else accounts._history([], chat, **kwargs)
    )

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.accounts.dest.send_file.call_args.args[1] is accounts.relay_messages[0].media
    assert run.engine.progress.transferred_count == 1


@pytest.mark.parametrize("dest_sees_source", [True, False])
async def test_files_of_a_protected_chat_are_downloaded_and_uploaded(dest_sees_source):
    messages = [_downloadable(message(i, media=_photo(i)), f"/tmp/{i}.jpg") for i in (1, 2)]
    accounts = FakeAccounts(messages, protected=True, dest_sees_source=dest_sees_source)

    run = await run_transfer(messages, accounts, mode="copy")

    sent = [call.args[1] for call in accounts.dest.send_file.call_args_list]
    assert [file for file in sent if isinstance(file, str)] == ["/tmp/1.jpg", "/tmp/2.jpg"]
    assert run.engine.progress.transferred_count == 2


async def test_no_relay_group_means_download_and_upload():
    msg = _downloadable(message(1, media=_photo()))
    accounts = FakeAccounts([msg], dest_sees_source=False)
    accounts.session_manager.ensure_relay_group = AsyncMock(side_effect=RuntimeError("no group"))

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.accounts.dest.send_file.call_args.args[1] == "/tmp/photo.jpg"


async def test_a_relay_group_that_is_not_to_be_had_is_asked_for_once():
    accounts = FakeAccounts([_downloadable(message(i, media=_photo())) for i in (1, 2, 3)], dest_sees_source=False)
    accounts.session_manager.ensure_relay_group = AsyncMock(side_effect=errors.ChannelsTooMuchError(request=None))

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.engine.progress.transferred_count == 3
    assert accounts.session_manager.ensure_relay_group.await_count == 1


async def test_a_relay_group_refused_for_the_moment_is_asked_for_again():
    accounts = FakeAccounts([_downloadable(message(i, media=_photo())) for i in (1, 2, 3)], dest_sees_source=False)
    passing = errors.FloodWaitError(request=None, capture=30)
    accounts.session_manager.ensure_relay_group = AsyncMock(side_effect=[passing, ("relay-as-a", "relay-as-b")])

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    sent = [call.args[1] for call in run.accounts.dest.send_file.call_args_list]
    assert sent == ["/tmp/photo.jpg", *(relayed.media for relayed in accounts.relay_messages)]


async def test_file_that_cannot_be_downloaded_is_skipped_not_fatal():
    accounts = FakeAccounts([_downloadable(message(1, media=_photo()), None), message(2, "after")], protected=True)

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.engine.status.value == "completed"
    assert run.accounts.sent_texts == ["after"]
    assert run.events_of("message_skipped") == [{"message_id": 1, "reason": "Photo could not be downloaded"}]


@pytest.mark.parametrize(
    ("media", "stays_a_file"),
    [
        (_document("audio/ogg", types.DocumentAttributeAudio(duration=3, voice=True)), False),
        (_document("video/mp4", types.DocumentAttributeVideo(duration=3, w=240, h=240, round_message=True)), False),
        (_document("image/png", types.DocumentAttributeFilename("scan.png")), True),
    ],
    ids=["voice message", "round video", "picture sent as a file"],
)
async def test_an_uploaded_file_becomes_the_same_kind_of_message(media, stays_a_file):
    accounts = FakeAccounts([_downloadable(message(1, media=media))], protected=True)

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    options = run.accounts.dest.send_file.call_args.kwargs
    assert options["attributes"] == media.document.attributes
    assert options["mime_type"] == media.document.mime_type
    assert options.get("force_document", False) is stays_a_file


# ── Albums ────────────────────────────────────────────────────────────


def _album(first_id: int = 1, count: int = 3, album: int = 77) -> list:
    return [
        _downloadable(message(first_id + n, f"p{n}" if n == 0 else "", media=_photo(n), album=album), f"/tmp/{n}.jpg")
        for n in range(count)
    ]


async def test_an_album_is_forwarded_as_one_album():
    run = await run_transfer([message(1, "before"), *_album(2), message(5, "after")])

    assert run.accounts.forwarded_ids == [1, [2, 3, 4], 5]
    assert run.engine.progress.transferred_count == 5


async def test_an_album_goes_through_the_relay_group_as_one_album():
    accounts = FakeAccounts(_album(), dest_sees_source=False)

    run = await run_transfer(accounts.messages, accounts)

    assert accounts.source.forward_messages.await_args.args[1] == [1, 2, 3]
    assert run.accounts.forwarded_ids == [[9001, 9002, 9003]]


async def test_neighbouring_albums_stay_apart():
    run = await run_transfer([*_album(1, 2, album=7), *_album(3, 2, album=8)])

    assert run.accounts.forwarded_ids == [[1, 2], [3, 4]]


@pytest.mark.parametrize("protected", [False, True], ids=["by reference", "uploaded"])
async def test_an_album_is_copied_as_one_album(protected):
    accounts = FakeAccounts(_album(), protected=protected)

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    call = accounts.dest.send_file.call_args
    expected = ["/tmp/0.jpg", "/tmp/1.jpg", "/tmp/2.jpg"] if protected else [m.media for m in accounts.messages]
    assert call.args[1] == expected
    assert call.kwargs["caption"] == ["p0", "", ""]
    assert run.engine.progress.transferred_count == 3


async def test_an_album_of_a_picture_file_and_a_document_is_uploaded_as_files():
    """Telegram takes no album that mixes photos and files."""
    album = [
        _downloadable(message(1, media=_document("image/jpeg"), album=7)),
        _downloadable(message(2, media=_document("application/pdf"), album=7)),
    ]
    accounts = FakeAccounts(album, protected=True)

    await run_transfer(accounts.messages, accounts, mode="copy")

    assert accounts.dest.send_file.call_args.kwargs["force_document"] is True


async def test_an_album_with_a_file_telegram_refuses_costs_that_file_only():
    accounts = FakeAccounts([*_album(), message(9, "after")], protected=True)

    send = accounts.dest.send_file.side_effect

    def refuse(entity, file, **kwargs):
        sent = send(entity, file, **kwargs)
        if isinstance(file, list):
            raise errors.GroupedMediaInvalidError(request=None)
        if file == "/tmp/1.jpg":
            raise errors.PhotoInvalidDimensionsError(request=None)
        return sent

    accounts.dest.send_file.side_effect = refuse

    run = await run_transfer(accounts.messages, accounts, mode="copy")

    assert run.engine.status.value == "completed"
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Telegram does not accept this file"}]
    assert run.engine.progress.transferred_count == 3


async def test_a_deleted_picture_does_not_hold_back_the_rest_of_its_album():
    accounts = FakeAccounts(_album())
    accounts.dest.forward_messages.side_effect = lambda entity, ids, source: [MagicMock(id=1), None, MagicMock(id=3)]

    run = await run_transfer(accounts.messages, accounts)

    assert run.engine.progress.transferred_count == 2
    assert run.events_of("message_skipped") == [{"message_id": 2, "reason": "Message ID invalid or deleted"}]


async def test_an_album_telegram_refuses_is_sent_message_by_message():
    accounts = FakeAccounts(_album())

    def refuse_albums(entity, ids, source):
        if isinstance(ids, list):
            raise errors.MediaCaptionTooLongError(request=None)
        return MagicMock(id=ids)

    accounts.dest.forward_messages.side_effect = refuse_albums

    run = await run_transfer(accounts.messages, accounts)

    assert run.accounts.forwarded_ids == [[1, 2, 3], 1, 2, 3]
    assert run.engine.progress.transferred_count == 3


async def test_every_message_of_an_album_waits_its_turn_and_counts(monkeypatch):
    """Sending an album in one request must not make a transfer faster than the limits allow."""
    acquired = []

    async def acquire(self, op="forward"):
        acquired.append(op)

    monkeypatch.setattr(RateLimiter, "acquire", acquire)

    run = await run_transfer(_album())

    assert acquired == ["forward"] * 3
    assert len(run.engine.rate_limiter._sent_at) == 3
    assert run.engine.rate_limiter._batch_counter == 3


# ── Replies ───────────────────────────────────────────────────────────


async def _persisted(accounts: FakeAccounts, **config):
    from app.database import init_db

    await init_db()
    engine = start_engine(accounts, persist_checkpoints=True)
    return await run_transfer(accounts.messages, accounts, engine=engine, **config)


def _sent_with_reply(accounts: FakeAccounts) -> list:
    return [call.kwargs.get("reply_to") for call in accounts.dest.send_message.call_args_list]


async def test_a_copied_reply_points_at_the_copy_of_the_message_it_answers():
    accounts = FakeAccounts([message(1, "question"), message(2, "answer", reply_to=1)])

    await _persisted(accounts, mode="copy")

    assert _sent_with_reply(accounts) == [None, 5001]


async def test_a_reply_finds_a_message_an_earlier_job_copied():
    accounts = FakeAccounts([message(1, "question")])
    await _persisted(accounts, mode="copy")
    later = FakeAccounts([message(1, "question"), message(2, "answer", reply_to=1)])

    await _persisted(later, mode="copy")

    assert later.sent_texts == ["answer"]
    assert _sent_with_reply(later) == [5001]


async def test_a_reply_to_something_that_was_not_transferred_is_sent_as_a_plain_message():
    accounts = FakeAccounts([message(2, "answer", reply_to=1)])

    await _persisted(accounts, mode="copy")

    assert _sent_with_reply(accounts) == [None]


async def test_a_reply_whose_copied_question_was_deleted_is_sent_as_a_plain_message():
    accounts = FakeAccounts([message(1, "question"), message(2, "answer", reply_to=1)])

    def send(entity, text, **options):
        if options.get("reply_to"):
            raise errors.MsgIdInvalidError(request=None)
        return MagicMock(id=5001)

    accounts.dest.send_message.side_effect = send

    run = await _persisted(accounts, mode="copy")

    assert run.engine.status.value == "completed"
    assert _sent_with_reply(accounts) == [None, 5001, None]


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
