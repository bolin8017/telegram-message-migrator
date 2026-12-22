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

The raw text is ``msg.message``. ``msg.text`` is that text rendered through
the client's parse mode (markdown), so sending it next to the original
entities would add literal ``**`` markers and shift the formatting.
"""

import logging
import tempfile

from telethon import errors, utils
from telethon.tl import types

from .error_strategies import FileTooLargeError, UnsupportedMediaError

logger = logging.getLogger(__name__)

_CAPTION_LIMIT = 1024  # Telegram media caption max length (longer text sent as separate message)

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


async def copy_messages(
    dest_client,
    dest_entity,
    msgs: list,
    *,
    files: list | None = None,
    reply_to: int | None = None,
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
        return await _copy_album(dest_client, dest_entity, msgs, files, reply, progress_cb, upload_limit)
    msg = msgs[0]
    file = files[0] if files else None
    sent = await _copy_single(dest_client, dest_entity, msg, file, reply, progress_cb, upload_limit)
    return {msg.id: _id_of(sent)}


async def copy_message(dest_client, dest_entity, msg, **options) -> None:
    """Re-create a single message; see :func:`copy_messages`."""
    await copy_messages(dest_client, dest_entity, [msg], **options)


def _id_of(sent) -> int | None:
    return getattr(sent, "id", None)


async def _copy_single(dest_client, dest_entity, msg, file, reply: dict, progress_cb, upload_limit):
    media = msg.media
    text = msg.message or ""

    if media is None or isinstance(media, types.MessageMediaWebPage):
        if not text:
            return None
        logger.debug("Sending text msg #%d", msg.id)
        return await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities, **reply)

    if type(media) in _RESENDABLE:
        return await _resend_media(dest_client, dest_entity, msg, reply)

    if msg.file is None:
        # Not a file and not something that can be sent again (game, invoice,
        # expired photo, a kind added to Telegram after this was written).
        if text:
            return await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities, **reply)
        raise UnsupportedMediaError(f"{_label(media)} cannot be copied")

    if file is not None:
        return await _send_file(dest_client, dest_entity, msg, file, reply)

    with tempfile.TemporaryDirectory() as tmpdir:
        path = await _download(msg, tmpdir, progress_cb, upload_limit)
        if not path:
            if text:
                logger.warning("Media download failed for msg #%d, sending text only", msg.id)
                return await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities, **reply)
            raise UnsupportedMediaError(f"{_label(media)} could not be downloaded")

        logger.debug("Uploading file for msg #%d", msg.id)
        upload = _upload_options(msg)
        if progress_cb:
            upload["progress_callback"] = progress_cb(msg.id, "upload", msg.file.size or 0)
        return await _send_file(dest_client, dest_entity, msg, path, {**reply, **upload})


async def _send_file(dest_client, dest_entity, msg, file, options: dict):
    """Send a file with the message's text as its caption, or after it if it is too long for one."""
    text = msg.message or ""
    if len(text) <= _CAPTION_LIMIT:
        return await dest_client.send_file(dest_entity, file, caption=text, formatting_entities=msg.entities, **options)
    sent = await dest_client.send_file(dest_entity, file, **options)
    await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities)
    return sent


async def _copy_album(
    dest_client, dest_entity, msgs: list, files: list | None, reply: dict, progress_cb, upload_limit
) -> dict[int, int | None]:
    texts = [msg.message or "" for msg in msgs]
    long_texts = [msg for msg, text in zip(msgs, texts) if len(text) > _CAPTION_LIMIT]
    options = {
        "caption": [text if len(text) <= _CAPTION_LIMIT else "" for text in texts],
        "formatting_entities": [
            (msg.entities or []) if len(text) <= _CAPTION_LIMIT else [] for msg, text in zip(msgs, texts)
        ],
        **reply,
    }
    if files is not None:
        sent = await dest_client.send_file(dest_entity, files, **options)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            paths = [await _download(msg, tmpdir, progress_cb, upload_limit) for msg in msgs]
            if not all(paths):
                raise UnsupportedMediaError("A file of the album could not be downloaded")
            # Pictures sent as files stay files.
            as_files = all(_upload_options(msg).get("force_document") for msg in msgs)
            sent = await dest_client.send_file(dest_entity, paths, force_document=as_files, **options)
    for msg in long_texts:
        await dest_client.send_message(dest_entity, msg.message, formatting_entities=msg.entities)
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
