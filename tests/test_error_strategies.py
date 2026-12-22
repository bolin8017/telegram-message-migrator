import pytest
from telethon import errors as tg
from telethon.errors import rpc_message_to_error
from telethon.tl.types import RpcError

from app.error_strategies import Strategy, classify

# Telethon RPCError subclasses require a `request` argument
_REQ = None


def test_classify_fatal_errors():
    assert classify(tg.AuthKeyUnregisteredError(request=_REQ))[0] == Strategy.fail
    assert classify(tg.UserDeactivatedBanError(request=_REQ))[0] == Strategy.fail


def test_classify_skip_errors():
    assert classify(tg.MessageIdInvalidError(request=_REQ))[0] == Strategy.skip
    assert classify(tg.ChatForwardsRestrictedError(request=_REQ))[0] == Strategy.skip


@pytest.mark.parametrize(
    "error",
    [tg.ChatWriteForbiddenError, tg.ChatAdminRequiredError, tg.UserBannedInChannelError, tg.UserIsBlockedError],
)
def test_a_destination_that_takes_nothing_ends_the_job(error):
    """Going on would only skip every remaining message, one by one."""
    assert classify(error(request=_REQ)) == (Strategy.fail, "Cannot write to destination chat")


@pytest.mark.parametrize(
    "message", ["CHAT_SEND_PHOTOS_FORBIDDEN", "CHAT_SEND_DOCS_FORBIDDEN", "CHAT_SEND_PLAIN_FORBIDDEN"]
)
def test_a_kind_of_message_the_destination_forbids_is_skipped(message):
    """Telethon has its own class for some of these only; both ways must be recognised."""
    error = rpc_message_to_error(RpcError(error_code=403, error_message=message), _REQ)

    assert classify(error) == (Strategy.skip, "The destination chat does not allow this kind of message")


def test_classify_retry_errors():
    assert classify(ConnectionError())[0] == Strategy.retry
    assert classify(OSError())[0] == Strategy.retry
    assert classify(TimeoutError())[0] == Strategy.retry
    assert classify(tg.MediaEmptyError(request=_REQ))[0] == Strategy.retry
    assert classify(tg.RpcCallFailError(request=_REQ))[0] == Strategy.retry


def test_classify_pause_errors():
    exc = tg.FloodWaitError(request=_REQ, capture=30)
    assert classify(exc)[0] == Strategy.pause


def test_classify_unknown_error():
    strategy, reason = classify(ValueError("something weird"))
    assert strategy == Strategy.fail
    assert reason == "Unexpected error"
