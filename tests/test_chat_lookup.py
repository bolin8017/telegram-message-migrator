"""Finding a chat by id when the client has not seen it yet.

Telegram takes a user or channel only together with its access hash. A
hosted session is stored as a StringSession, which keeps no access hashes,
so after a server restart every chat id is unknown until the account's chat
list has been read again.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telethon.tl import types

from app.entities import ChatNotFoundError, resolve_chat

CHANNEL = -1001234


def _client(dialog_ids: list[int], known: set[int] | None = None) -> MagicMock:
    client = MagicMock()
    client.known = known or set()
    client.list_reads = 0

    async def get_entity(chat):
        if chat not in client.known:
            raise ValueError("Could not find the input entity")
        return f"entity-{chat}"

    async def iter_dialogs(*args, **kwargs):
        client.list_reads += 1
        for dialog_id in dialog_ids:
            client.known.add(dialog_id)
            yield SimpleNamespace(id=dialog_id, entity=f"entity-{dialog_id}")

    client.get_entity = AsyncMock(side_effect=get_entity)
    client.iter_dialogs = iter_dialogs
    return client


async def test_a_known_chat_needs_no_chat_list():
    client = _client([], known={CHANNEL})

    assert await resolve_chat(client, CHANNEL) == f"entity-{CHANNEL}"
    assert client.list_reads == 0


async def test_an_unknown_chat_is_found_in_the_chat_list():
    client = _client([1, 2, CHANNEL])

    assert await resolve_chat(client, CHANNEL) == f"entity-{CHANNEL}"


async def test_a_chat_the_account_does_not_have_is_reported():
    with pytest.raises(ChatNotFoundError):
        await resolve_chat(_client([1, 2]), CHANNEL)


@pytest.mark.parametrize(
    "gone",
    [
        types.ChannelForbidden(id=1234, access_hash=1, title="Family"),
        types.ChatForbidden(id=1234, title="Family"),
    ],
)
async def test_a_chat_the_account_was_removed_from_is_reported(gone):
    """Telegram answers with an object that says so, not with an error."""
    client = _client([])
    client.get_entity = AsyncMock(return_value=gone)

    with pytest.raises(ChatNotFoundError):
        await resolve_chat(client, CHANNEL)


async def test_the_chat_list_is_not_read_again_for_every_missing_chat():
    client = _client([1, 2])

    for missing in (CHANNEL, CHANNEL - 1, CHANNEL - 2):
        with pytest.raises(ChatNotFoundError):
            await resolve_chat(client, missing)

    assert client.list_reads == 1
