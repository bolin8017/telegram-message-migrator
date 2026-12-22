"""Looking up chats by id.

Telegram accepts a user, channel or supergroup only together with its access
hash. Telethon remembers the hashes it has seen, but a StringSession (what a
hosted session is stored as) keeps none of them, so after a restart a chat id
means nothing until the account's chat list has been read again.
"""

import time
from weakref import WeakKeyDictionary

from telethon import utils
from telethon.tl import types

_LIST_READ_TTL = 600  # seconds; a chat missing from a list read this recently is not looked for again

_list_read_at: WeakKeyDictionary = WeakKeyDictionary()  # client -> when its whole chat list was last read


# What Telegram returns for a chat the account was removed from or that was deleted.
_NO_ACCESS = (types.ChannelForbidden, types.ChatForbidden)


class ChatNotFoundError(ValueError):
    """The account has no chat with this id, or no longer has access to it."""


async def resolve_chat(client, chat):
    """The entity of *chat* (an id as listed by ``iter_dialogs``, or a peer) for this client.

    Raises:
        ChatNotFoundError: The chat is not in the account's chat list, or the account has no access to it.
    """
    entity = await _look_up(client, chat, client.get_entity, "entity")
    if isinstance(entity, _NO_ACCESS):
        raise ChatNotFoundError(f"The account has no access to chat {chat}")
    return entity


async def resolve_peer(client, chat):
    """What requests about *chat* need (its input peer); no request if the client knows the chat.

    Raises:
        ChatNotFoundError: The chat is not in the account's chat list.
    """
    return await _look_up(client, chat, client.get_input_entity, "input_entity")


async def _look_up(client, chat, known, dialog_attribute: str):
    try:
        return await known(chat)
    except ValueError:
        pass  # not seen by this client yet

    chat_id = chat if isinstance(chat, int) else utils.get_peer_id(chat)
    read_at = _list_read_at.get(client)
    if read_at is None or time.monotonic() - read_at > _LIST_READ_TTL:
        async for dialog in client.iter_dialogs():
            if dialog.id == chat_id:
                return getattr(dialog, dialog_attribute)
        _list_read_at[client] = time.monotonic()
    raise ChatNotFoundError(f"Chat {chat_id} is not in the account's chat list")


def has_shared_message_ids(entity) -> bool:
    """Whether a message in this chat has the same id for every member.

    True for channels and supergroups. Private chats and basic groups number
    messages per account (https://core.telegram.org/api/updates), so an id
    read by one account names a different message for another.
    """
    return isinstance(entity, types.Channel)
