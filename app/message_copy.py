"""Shared message copy utility for transfer engine and live forwarder.

Copy mode re-creates a message through the destination account. What that
means depends on what the message carries:

==============================  ===============================================
Message carries                 Copy does
==============================  ===============================================
text only                       send the raw text with its formatting entities
text + link preview             send the text; Telegram rebuilds the preview
photo / document (any file)     send the file again by reference if the
                                destination account has one, else download and
                                upload it; raw text as caption
album                           the same, as one album
location, venue, contact,       re-send the media object itself (no download)
dice, poll
anything else                   raise UnsupportedMediaError -> message skipped
==============================  ===============================================

A message can begin with a line that says who wrote it and when (*origin*).
It never causes an extra message: where the text would become too long, or the
kind of message has no text (location, poll, sticker...), it is left out.

The raw text is ``msg.message``. ``msg.text`` is that text rendered through
the client's parse mode (markdown), so sending it next to the original
entities would add literal ``**`` markers and shift the formatting.
"""

import copy
import logging
import tempfile
from typing import NamedTuple

from telethon import errors, helpers, utils
from telethon.tl import types

from .error_strategies import FileTooLargeError, UnsupportedMediaError

logger = logging.getLogger(__name__)

_CAPTION_LIMIT = 1024  # Telegram media caption max length (longer text sent as separate message)
_TEXT_LIMIT = 4096  # Telegram's limit for the text of a message

# Media that is a small value object rather than a file: the destination
# account can send it again as-is.
_RESENDABLE: dict[type, str] = {
    types.MessageMediaGeo: "Location",
    types.MessageMediaGeoLive: "Live location",
    types.MessageMediaVenue: "Venue",
    types.MessageMediaContact: "Contact",
    types.MessageMediaDice: "Dice",
    types.MessageMediaPoll: "Poll",
}

# Names for the reason shown to the user when a message cannot be copied.
_LABELS: dict[type, str] = {
    **_RESENDABLE,
    types.MessageMediaPhoto: "Photo",
    types.MessageMediaDocument: "File",
    types.MessageMediaGame: "Game",
    types.MessageMediaInvoice: "Invoice",
}


def _label(media) -> str:
    return _LABELS.get(type(media), "This kind of message")


def is_file(msg) -> bool:
    """Whether the message carries a photo or document (and not only a link preview)."""
    return msg.file is not None and not isinstance(msg.media, types.MessageMediaWebPage)


def _has_no_caption(media) -> bool:
    """Stickers and round videos are files that Telegram shows without a text."""
    document = getattr(media, "document", None)
    return isinstance(document, types.Document) and any(
        isinstance(attribute, types.DocumentAttributeSticker)
        or (isinstance(attribute, types.DocumentAttributeVideo) and attribute.round_message)
        for attribute in document.attributes
    )


class _Content(NamedTuple):
    """The text of a message as it is sent."""

    text: str
    entities: list | None


def _content_of(msg, origin: str | None = None) -> _Content:
    text = msg.message or ""
    if not origin or type(msg.media) in _RESENDABLE or _has_no_caption(msg.media):
        return _Content(text, msg.entities)
    line = f"{origin}\n" if text else origin
    limit = _CAPTION_LIMIT if is_file(msg) and len(text) <= _CAPTION_LIMIT else _TEXT_LIMIT
    if len(line) + len(text) > limit:
        return _Content(text, msg.entities)
    # Telegram counts positions in UTF-16 units.
    entities: list = [types.MessageEntityBold(0, len(helpers.add_surrogate(origin)))]
    for entity in msg.entities or []:
        moved = copy.copy(entity)
        moved.offset += len(helpers.add_surrogate(line))
        entities.append(moved)
    return _Content(line + text, entities)


async def copy_messages(
    dest_client,
    dest_entity,
    msgs: list,
    *,
    files: list | None = None,
    reply_to: int | None = None,
    origin: str | None = None,
    progress_cb=None,
    upload_limit: int | None = None,
) -> dict[int, int | None]:
    """Re-create one message, or the messages of one album, in *dest_entity*.

    Args:
        dest_client: Telethon client for the destination account.
        dest_entity: Destination chat/user entity.
        msgs: Source Telethon messages.
        files: Per message, the media to send as the destination account can
            reference it. Without it files are downloaded and uploaded.
        reply_to: Id of the message at the destination that this one replies to.
        origin: A line to begin the message with (for an album: its first
            message), in bold: who wrote it and when.
        progress_cb: Optional callable(msg_id, phase, total_bytes) returning a
            Telethon progress_callback for download/upload tracking.
        upload_limit: Max size in bytes of an uploaded file.

    Returns:
        The id at the destination of each message, by source message id.

    Raises:
        UnsupportedMediaError: A message cannot be copied; the caller skips it.
        FileTooLargeError: A file to upload exceeds *upload_limit*.
    """
    # Only passed when there is something to say, so callers without replies see no difference.
    reply = {"reply_to": reply_to} if reply_to is not None else {}
    if len(msgs) > 1:
        contents = [_content_of(msg, origin if i == 0 else None) for i, msg in enumerate(msgs)]
        return await _copy_album(dest_client, dest_entity, msgs, contents, files, reply, progress_cb, upload_limit)
    msg = msgs[0]
    file = files[0] if files else None
    content = _content_of(msg, origin)
    sent = await _copy_single(dest_client, dest_entity, msg, content, file, reply, progress_cb, upload_limit)
    return {msg.id: _id_of(sent)}


async def copy_message(dest_client, dest_entity, msg, **options) -> None:
    """Re-create a single message; see :func:`copy_messages`."""
    await copy_messages(dest_client, dest_entity, [msg], **options)


def _id_of(sent) -> int | None:
    return getattr(sent, "id", None)


async def _copy_single(dest_client, dest_entity, msg, content: _Content, file, reply: dict, progress_cb, upload_limit):
    media = msg.media
    has_text = bool(msg.message)

    if media is None or isinstance(media, types.MessageMediaWebPage):
        if not has_text:
            return None
        logger.debug("Sending text msg #%d", msg.id)
        return await _send_text(dest_client, dest_entity, content, reply)

    if type(media) in _RESENDABLE:
        return await _resend_media(dest_client, dest_entity, msg, reply)

    if msg.file is None:
        # Not a file and not something that can be sent again (game, invoice,
        # expired photo, a kind added to Telegram after this was written).
        if has_text:
            return await _send_text(dest_client, dest_entity, content, reply)
        raise UnsupportedMediaError(f"{_label(media)} cannot be copied")

    if file is not None:
        return await _send_file(dest_client, dest_entity, content, file, reply)

    with tempfile.TemporaryDirectory() as tmpdir:
        path = await _download(msg, tmpdir, progress_cb, upload_limit)
        if not path:
            if has_text:
                logger.warning("Media download failed for msg #%d, sending text only", msg.id)
                return await _send_text(dest_client, dest_entity, content, reply)
            raise UnsupportedMediaError(f"{_label(media)} could not be downloaded")

        logger.debug("Uploading file for msg #%d", msg.id)
        upload = _upload_options(msg)
        if progress_cb:
            upload["progress_callback"] = progress_cb(msg.id, "upload", msg.file.size or 0)
        return await _send_file(dest_client, dest_entity, content, path, {**reply, **upload})


async def _send_text(dest_client, dest_entity, content: _Content, options: dict):
    return await dest_client.send_message(dest_entity, content.text, formatting_entities=content.entities, **options)


async def _send_file(dest_client, dest_entity, content: _Content, file, options: dict):
    """Send a file with the message's text as its caption, or after it if it is too long for one."""
    if len(content.text) <= _CAPTION_LIMIT:
        return await dest_client.send_file(
            dest_entity, file, caption=content.text, formatting_entities=content.entities, **options
        )
    sent = await dest_client.send_file(dest_entity, file, **options)
    await _send_text(dest_client, dest_entity, content, {})
    return sent


async def _copy_album(
    dest_client,
    dest_entity,
    msgs: list,
    contents: list[_Content],
    files: list | None,
    reply: dict,
    progress_cb,
    upload_limit,
) -> dict[int, int | None]:
    captions = [content if len(content.text) <= _CAPTION_LIMIT else _Content("", None) for content in contents]
    options = {
        "caption": [caption.text for caption in captions],
        "formatting_entities": [caption.entities or [] for caption in captions],
        **reply,
    }
    if files is not None:
        sent = await dest_client.send_file(dest_entity, files, **options)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            paths = [await _download(msg, tmpdir, progress_cb, upload_limit) for msg in msgs]
            if not all(paths):
                raise UnsupportedMediaError("A file of the album could not be downloaded")
            # A picture that was sent as a file stays one, also next to other kinds
            # of files: Telegram takes no album that mixes photos and files.
            as_files = any(_upload_options(msg).get("force_document") for msg in msgs)
            sent = await dest_client.send_file(dest_entity, paths, force_document=as_files, **options)
    for content in contents:
        if len(content.text) > _CAPTION_LIMIT:
            await _send_text(dest_client, dest_entity, content, {})
    return {msg.id: _id_of(new) for msg, new in zip(msgs, sent)}


async def _resend_media(dest_client, dest_entity, msg, reply: dict):
    label = _label(msg.media)
    try:
        input_media = utils.get_input_media(msg.media)
    except TypeError as exc:
        raise UnsupportedMediaError(f"{label} cannot be copied") from exc
    try:
        return await dest_client.send_file(dest_entity, input_media, **reply)
    except errors.BadRequestError as exc:
        # Telegram refused this particular object (for example a quiz poll,
        # whose correct answer is hidden from non-voters).
        logger.info("Re-sending %s of msg #%d was refused: %s", label.lower(), msg.id, exc)
        raise UnsupportedMediaError(f"{label} could not be copied") from exc


async def _download(msg, directory: str, progress_cb, upload_limit: int | None) -> str | None:
    file_size = msg.file.size or 0
    if upload_limit and file_size > upload_limit:
        size_gb = round(file_size / (1024**3), 1)
        limit_gb = round(upload_limit / (1024**3), 1)
        raise FileTooLargeError(f"File too large ({size_gb} GB, limit {limit_gb} GB)")

    options: dict = {"file": directory}
    if progress_cb:
        options["progress_callback"] = progress_cb(msg.id, "download", file_size)
    logger.debug("Downloading media for msg #%d (%d bytes)", msg.id, file_size)
    return await msg.download_media(**options)


def _upload_options(msg) -> dict:
    """What an uploaded file must be told to become the same kind of message again.

    A file on disk no longer says whether it was a voice message, a round
    video, a sticker, or a picture sent as a file.
    """
    document = getattr(msg.media, "document", None)
    if not isinstance(document, types.Document):
        return {}
    options: dict = {"attributes": document.attributes, "mime_type": document.mime_type}
    if document.mime_type.startswith("image/"):
        options["force_document"] = True
    return options
