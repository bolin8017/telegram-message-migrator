"""Centralized error classification for Telegram API errors.

Maps Telethon exception types to recovery strategies so the transfer engine
can handle them consistently without a long if/elif chain.
"""

import re
from enum import StrEnum

from telethon import errors as tg

from .entities import ChatNotFoundError


class Strategy(StrEnum):
    retry = "retry"  # exponential backoff, up to max attempts
    skip = "skip"  # mark message as skipped, continue
    pause = "pause"  # wait as long as Telegram asks, then go on
    fail = "fail"  # abort entire job (fatal)


class FileTooLargeError(Exception):
    """Raised when a file exceeds Telegram's upload limit."""


class UnsupportedMediaError(Exception):
    """A message cannot be re-created in copy mode.

    The message is the user-facing reason ("Game cannot be copied"); it is
    written by this application and safe to show.
    """


# Errors about the account rather than about one message or chat: another job
# of the same account would end the same way.
ACCOUNT_ERRORS = (
    tg.AuthKeyUnregisteredError,
    tg.AuthKeyDuplicatedError,
    tg.SessionRevokedError,
    tg.SessionExpiredError,
    tg.UserDeactivatedBanError,
    tg.UserDeactivatedError,
    tg.PeerFloodError,
    tg.UserRestrictedError,
    tg.ChannelsTooMuchError,
)

# The ones after which the account has to log in again.
LOGIN_ERRORS = (
    tg.AuthKeyUnregisteredError,
    tg.AuthKeyDuplicatedError,
    tg.SessionRevokedError,
    tg.SessionExpiredError,
    tg.UserDeactivatedBanError,
    tg.UserDeactivatedError,
)

# CHAT_SEND_PHOTOS_FORBIDDEN, CHAT_SEND_DOCS_FORBIDDEN, ...: Telethon has a class
# for some of them only.
_KIND_FORBIDDEN = re.compile(r"CHAT_?SEND_?\w+_?FORBIDDEN", re.IGNORECASE)

_KIND_NOT_ALLOWED = "The destination chat does not allow this kind of message"

# About the file or album in hand; the next message may be fine.
_REFUSED_FILE = (
    tg.MediaInvalidError,
    tg.GroupedMediaInvalidError,
    tg.MultiMediaTooLongError,
    tg.DocumentInvalidError,
    tg.ImageProcessFailedError,
    tg.PhotoExtInvalidError,
    tg.PhotoInvalidError,
    tg.PhotoInvalidDimensionsError,
    tg.PhotoSaveFileInvalidError,
    tg.VideoContentTypeInvalidError,
    tg.VideoFileInvalidError,
)

# (exception_type, strategy, human-readable reason)
_ERROR_MAP: list[tuple[type, Strategy, str]] = [
    # ── Fatal: stop the job ──
    (tg.AuthKeyUnregisteredError, Strategy.fail, "Auth key expired — re-login required"),
    (tg.AuthKeyDuplicatedError, Strategy.fail, "Auth key expired — re-login required"),
    (tg.SessionRevokedError, Strategy.fail, "Auth key expired — re-login required"),
    (tg.SessionExpiredError, Strategy.fail, "Auth key expired — re-login required"),
    (tg.UserDeactivatedBanError, Strategy.fail, "Account deactivated or banned"),
    (tg.UserDeactivatedError, Strategy.fail, "Account deactivated"),
    (tg.PeerFloodError, Strategy.fail, "Telegram has limited this account from sending messages"),
    (tg.UserRestrictedError, Strategy.fail, "Telegram does not let this account create groups or channels"),
    (tg.ChannelsTooMuchError, Strategy.fail, "This account is in as many groups and channels as Telegram allows"),
    (ChatNotFoundError, Strategy.fail, "Chat not found in this account"),
    # Nothing can be sent to the destination, whatever the message.
    (tg.ChatWriteForbiddenError, Strategy.fail, "Cannot write to destination chat"),
    (tg.ChatAdminRequiredError, Strategy.fail, "Cannot write to destination chat"),
    (tg.ChatGuestSendForbiddenError, Strategy.fail, "Cannot write to destination chat"),
    (tg.ChatRestrictedError, Strategy.fail, "Cannot write to destination chat"),
    (tg.UserBannedInChannelError, Strategy.fail, "Cannot write to destination chat"),
    (tg.UserIsBlockedError, Strategy.fail, "Cannot write to destination chat"),
    (tg.InputUserDeactivatedError, Strategy.fail, "Cannot write to destination chat"),
    (tg.ChannelPrivateError, Strategy.fail, "The account no longer has access to the chat"),
    # ── Skip: cannot transfer this message ──
    (FileTooLargeError, Strategy.skip, "File too large to upload"),
    (tg.MessageIdInvalidError, Strategy.skip, "Message ID invalid or deleted"),
    (tg.MediaCaptionTooLongError, Strategy.skip, "Caption too long"),
    (tg.MessageTooLongError, Strategy.skip, "Message text too long"),
    (tg.FilePartsInvalidError, Strategy.skip, "File too large to upload"),
    (tg.FilePartTooBigError, Strategy.skip, "File part too large"),
    (tg.FilePartSizeInvalidError, Strategy.skip, "Invalid file size for upload"),
    (tg.ChatForwardsRestrictedError, Strategy.skip, "Forwards restricted in this chat"),
    (tg.MediaEmptyError, Strategy.retry, "Media unavailable"),
    (tg.FileReferenceExpiredError, Strategy.retry, "File reference expired"),
    (tg.FileReferenceInvalidError, Strategy.retry, "File reference expired"),
    (tg.FileReferenceEmptyError, Strategy.retry, "File reference expired"),
    (tg.VoiceMessagesForbiddenError, Strategy.skip, _KIND_NOT_ALLOWED),
    *((refused, Strategy.skip, "Telegram does not accept this file") for refused in _REFUSED_FILE),
    # ── Pause: Telegram says how long to wait ──
    (tg.FloodWaitError, Strategy.pause, "Rate limited by Telegram"),
    (tg.FloodPremiumWaitError, Strategy.pause, "Rate limited by Telegram"),
    (tg.SlowModeWaitError, Strategy.pause, "Slow mode in the destination chat"),
    # ── Retry: transient errors ──
    (tg.ServerError, Strategy.retry, "Telegram had an internal error"),
    (tg.TimedOutError, Strategy.retry, "Telegram had an internal error"),
    (ConnectionError, Strategy.retry, "Connection lost"),
    (OSError, Strategy.retry, "Network error"),
    (TimeoutError, Strategy.retry, "Request timeout"),
]


def classify(exc: Exception) -> tuple[Strategy, str]:
    """Return (strategy, reason) for the given exception."""
    if isinstance(exc, UnsupportedMediaError):
        return Strategy.skip, str(exc)
    for exc_type, strategy, reason in _ERROR_MAP:
        if isinstance(exc, exc_type):
            return strategy, reason
    if isinstance(exc, tg.RPCError) and _KIND_FORBIDDEN.search(f"{type(exc).__name__} {getattr(exc, 'message', '')}"):
        return Strategy.skip, _KIND_NOT_ALLOWED
    # Unknown errors: fail rather than retry (non-transient assumption —
    # programming bugs and unexpected errors won't fix themselves on retry)
    return Strategy.fail, "Unexpected error"
