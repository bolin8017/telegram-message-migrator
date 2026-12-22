"""Copies can begin with who wrote the message and when (`show_origin`).

Forwarded messages name their author, but every transferred message carries
the date of the transfer. In copy mode both can be written into the text. The
line never causes an extra message, which would escape the rate limiter: where
it does not fit, the message is copied without it.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from telethon import errors
from telethon.tl import types

from app.models import TransferJobCreate

from .engine_harness import FakeAccounts, message, run_transfer
from .test_copy_fidelity import LOCATION, engine_settings, instant_rate_limits  # noqa: F401

ADA = types.User(id=5, first_name="Ada", last_name="Lovelace")
WRITTEN = datetime(2024, 3, 5, 6, 20, tzinfo=UTC)
LINE = "Ada Lovelace · 2024-03-05 14:20"


def _file(*attributes) -> types.MessageMediaDocument:
    return types.MessageMediaDocument(
        document=types.Document(
            id=1,
            access_hash=1,
            file_reference=b"",
            date=None,
            mime_type="application/pdf",
            size=10,
            dc_id=1,
            attributes=list(attributes),
        )
    )


async def _copy(*messages, accounts=None, **config):
    config = {"mode": "copy", "show_origin": True, "timezone": "Asia/Taipei", **config}
    return (await run_transfer(list(messages), accounts, **config)).accounts


async def test_a_copy_begins_with_the_writer_and_the_time_in_the_users_time_zone():
    accounts = await _copy(message(1, "hello", sender=ADA, date=WRITTEN))

    assert accounts.sent_texts == [f"{LINE}\nhello"]


async def test_formatting_moves_along_with_the_text():
    """Positions count UTF-16 units: an emoji in the name takes two."""
    writer = types.User(id=6, first_name="Ada 🚀")
    bold = types.MessageEntityItalic(offset=2, length=3)
    original = message(1, "a bcd", entities=[bold], sender=writer, date=WRITTEN)

    accounts = await _copy(original)

    text = accounts.sent_texts[0].encode("utf-16-le")
    header, moved = accounts.dest.send_message.call_args.kwargs["formatting_entities"]
    assert text[: header.length * 2].decode("utf-16-le") == "Ada 🚀 · 2024-03-05 14:20"
    assert text[moved.offset * 2 : (moved.offset + moved.length) * 2].decode("utf-16-le") == "bcd"
    assert bold.offset == 2  # the original is read again when an attempt fails


async def test_without_the_option_nothing_is_added():
    accounts = await _copy(message(1, "hello", sender=ADA, date=WRITTEN), show_origin=False)

    assert accounts.sent_texts == ["hello"]


async def test_a_file_without_text_gets_the_line_as_its_caption():
    accounts = await _copy(message(1, media=_file(), sender=ADA, date=WRITTEN))

    assert accounts.dest.send_file.call_args.kwargs["caption"] == LINE


async def test_an_album_says_it_once():
    accounts = await _copy(
        message(1, "first", media=_file(), album=9, sender=ADA, date=WRITTEN),
        message(2, "second", media=_file(), album=9, sender=ADA, date=WRITTEN),
    )

    assert accounts.dest.send_file.call_args.kwargs["caption"] == [f"{LINE}\nfirst", "second"]


@pytest.mark.parametrize(
    "original",
    [
        message(1, "x" * 4090, sender=ADA, date=WRITTEN),
        message(1, "x" * 1020, media=_file(), sender=ADA, date=WRITTEN),
        message(1, media=LOCATION, sender=ADA, date=WRITTEN),
        message(
            1,
            media=_file(types.DocumentAttributeSticker(alt="", stickerset=types.InputStickerSetEmpty())),
            sender=ADA,
            date=WRITTEN,
        ),
    ],
    ids=["long text", "long caption", "location", "sticker"],
)
async def test_the_line_never_causes_a_second_message(original):
    accounts = await _copy(original)

    calls = accounts.dest.send_message.call_args_list + accounts.dest.send_file.call_args_list
    assert len(calls) == 1
    assert LINE not in str(calls)


async def test_a_channel_post_carries_the_signature_or_only_the_time():
    accounts = await _copy(
        message(1, "signed", post=True, post_author="Editor", date=WRITTEN),
        message(2, "unsigned", post=True, date=WRITTEN),
    )

    assert accounts.sent_texts == ["Editor · 2024-03-05 14:20\nsigned", "2024-03-05 14:20\nunsigned"]


@pytest.mark.parametrize("failure", [None, ValueError("unknown"), errors.UserIdInvalidError(request=None)])
async def test_a_writer_that_did_not_come_along_is_looked_up_once(failure):
    messages = [message(n, "hello", sender=ADA, date=WRITTEN) for n in (1, 2, 3)]
    for msg in messages:
        msg._sender = None
    accounts = FakeAccounts(messages)
    find_chat = accounts.source.get_entity.side_effect
    lookups = []

    def get_entity(wanted):
        if wanted != ADA.id:
            return find_chat(wanted)
        lookups.append(wanted)
        if failure:
            raise failure
        return ADA

    accounts.source.get_entity = AsyncMock(side_effect=get_entity)

    await _copy(*messages, accounts=accounts)

    assert lookups == [ADA.id]
    assert accounts.sent_texts == [f"{'2024-03-05 14:20' if failure else LINE}\nhello"] * 3


def test_an_unknown_time_zone_is_refused():
    with pytest.raises(ValidationError, match="Unknown time zone"):
        TransferJobCreate(source_chat_id=1, timezone="Mars/Olympus")
