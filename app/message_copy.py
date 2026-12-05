"""Shared message copy utility for transfer engine and live forwarder.

Copy mode re-creates a message through the destination account. What that
means depends on what the message carries:

==============================  ===============================================
Message carries                 Copy does
==============================  ===============================================
text only                       send the raw text with its formatting entities
text + link preview             send the text; Telegram rebuilds the preview
photo / document (any file)     download, re-upload, raw text as caption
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


async def copy_message(dest_client, dest_entity, msg, *, progress_cb=None, upload_limit: int | None = None) -> None:
    """Re-create *msg* in *dest_entity* through *dest_client*.

    Args:
        dest_client: Telethon client for the destination account.
        dest_entity: Destination chat/user entity.
        msg: Source Telethon message object.
        progress_cb: Optional callable(msg_id, phase, total_bytes) returning a
            Telethon progress_callback for download/upload tracking.
        upload_limit: Max file size in bytes. Raises FileTooLargeError if exceeded.

    Raises:
        UnsupportedMediaError: The message cannot be copied; the caller skips it.
        FileTooLargeError: The file exceeds *upload_limit*.
    """
    media = msg.media
    text = msg.message or ""

    if media is None or isinstance(media, types.MessageMediaWebPage):
        if text:
            logger.debug("Sending text msg #%d", msg.id)
            await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities)
        return

    if type(media) in _RESENDABLE:
        await _resend_media(dest_client, dest_entity, msg)
        return

    if msg.file is None:
        # Not a file and not something that can be sent again (game, invoice,
        # expired photo, a kind added to Telegram after this was written).
        if text:
            await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities)
            return
        raise UnsupportedMediaError(f"{_label(media)} cannot be copied")

    await _copy_file(dest_client, dest_entity, msg, text, progress_cb, upload_limit)


async def _resend_media(dest_client, dest_entity, msg) -> None:
    label = _label(msg.media)
    try:
        input_media = utils.get_input_media(msg.media)
    except TypeError as exc:
        raise UnsupportedMediaError(f"{label} cannot be copied") from exc
    try:
        await dest_client.send_file(dest_entity, input_media)
    except errors.BadRequestError as exc:
        # Telegram refused this particular object (for example a quiz poll,
        # whose correct answer is hidden from non-voters).
        logger.info("Re-sending %s of msg #%d was refused: %s", label.lower(), msg.id, exc)
        raise UnsupportedMediaError(f"{label} could not be copied") from exc


async def _copy_file(dest_client, dest_entity, msg, text: str, progress_cb, upload_limit: int | None) -> None:
    file_size = msg.file.size or 0

    if upload_limit and file_size > upload_limit:
        size_gb = round(file_size / (1024**3), 1)
        limit_gb = round(upload_limit / (1024**3), 1)
        raise FileTooLargeError(f"File too large ({size_gb} GB, limit {limit_gb} GB)")

    with tempfile.TemporaryDirectory() as tmpdir:
        download_kwargs: dict = {"file": tmpdir}
        if progress_cb:
            download_kwargs["progress_callback"] = progress_cb(msg.id, "download", file_size)

        logger.debug("Downloading media for msg #%d (%d bytes)", msg.id, file_size)
        path = await msg.download_media(**download_kwargs)

        if not path:
            if text:
                logger.warning("Media download failed for msg #%d, sending text only", msg.id)
                await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities)
                return
            raise UnsupportedMediaError(f"{_label(msg.media)} could not be downloaded")

        upload_kwargs: dict = {}
        if progress_cb:
            upload_kwargs["progress_callback"] = progress_cb(msg.id, "upload", file_size)

        logger.debug("Uploading file for msg #%d", msg.id)
        if len(text) <= _CAPTION_LIMIT:
            await dest_client.send_file(
                dest_entity,
                path,
                caption=text,
                formatting_entities=msg.entities,
                **upload_kwargs,
            )
        else:
            await dest_client.send_file(dest_entity, path, **upload_kwargs)
            await dest_client.send_message(dest_entity, text, formatting_entities=msg.entities)
