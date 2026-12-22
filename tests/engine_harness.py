"""Test doubles for driving the transfer loop without Telegram.

Messages are real Telethon ``Message`` objects bound to an unconnected
client, so properties such as ``.text`` (which depends on the client's
parse mode), ``.file`` and ``.media`` behave as they do in production.
Only the network-facing calls of the two account clients are replaced.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import types
from telethon.tl.custom.message import Message

from app.models import TransferJobCreate
from app.transfer_engine import TransferEngine

SOURCE_CHAT_ID = 1000
BASE_DATE = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

_offline_client = None


def _client() -> TelegramClient:
    """One unconnected client shared by all fake messages (never used for I/O)."""
    global _offline_client
    if _offline_client is None:
        _offline_client = TelegramClient(StringSession(), 1, "offline")
    return _offline_client


def message(
    msg_id: int,
    text: str = "",
    *,
    entities: list | None = None,
    media=None,
    date: datetime | None = None,
    action=None,
    album: int | None = None,
    reply_to: int | None = None,
    sender: types.User | None = None,
    **fields,
) -> Message:
    """A real Telethon message. By default message *n* is sent *n* minutes after BASE_DATE."""
    msg = Message(
        id=msg_id,
        peer_id=types.PeerChannel(SOURCE_CHAT_ID),
        date=date or BASE_DATE + timedelta(minutes=msg_id),
        message=text,
        entities=entities,
        media=media,
        action=action,  # set for service messages ("X joined the group")
        grouped_id=album,
        reply_to=types.MessageReplyHeader(reply_to_msg_id=reply_to) if reply_to else None,
        from_id=types.PeerUser(sender.id) if sender else None,
        **fields,
    )
    msg._client = _client()
    msg._sender = sender
    return msg


@dataclass
class FakeAccounts:
    """The two account clients as the engine sees them."""

    messages: list[Message]
    dest_sees_source: bool = True  # False: the destination account is not in the source chat
    protected: bool = False  # True: the source chat forbids forwarding and saving its content
    source_entity: object = field(
        default_factory=lambda: types.Channel(id=SOURCE_CHAT_ID, title="src", photo=None, date=None)
    )
    account_ids: dict = field(default_factory=lambda: {"account_a": 111, "account_b": 222})  # Telegram user ids
    source: MagicMock = field(default_factory=MagicMock)
    dest: MagicMock = field(default_factory=MagicMock)
    session_manager: MagicMock = field(default_factory=MagicMock)

    def __post_init__(self) -> None:
        self.reads: list[dict] = []  # keyword arguments of every history read
        self.source.iter_messages = self._iter_messages
        self.relay_messages: list[Message] = []  # what the relay group holds, as the destination account sees it
        self.source.forward_messages = AsyncMock(side_effect=self._forward_to_relay)
        self.source.get_entity = AsyncMock(side_effect=lambda chat_id: self.source_entity)
        self.source.get_input_entity = AsyncMock(side_effect=lambda chat_id: chat_id)
        self.source.iter_dialogs = self._no_dialogs
        self.dest.iter_dialogs = self._no_dialogs
        self.dest.get_entity = AsyncMock(side_effect=self._dest_get_entity)
        self.dest.get_me = AsyncMock(return_value="dest-self")
        self.dest.forward_messages = AsyncMock(side_effect=lambda entity, ids, source: self._arrive(ids))
        self.dest.send_message = AsyncMock(side_effect=lambda entity, text, **kwargs: self._arrive(0))
        self.dest.send_file = AsyncMock(side_effect=self._send_file)
        self.dest.iter_messages = self._dest_iter_messages
        self._last_new_id = 5000
        # `await dest_client(SomeRequest())` — raw requests are not supported by the fake.
        self.dest.side_effect = NotImplementedError("raw Telegram request")
        self.session_manager.get_client = lambda account: self.source if account == "account_a" else self.dest
        self.session_manager.get_account_id = AsyncMock(side_effect=lambda account: self.account_ids[account])
        self.session_manager.cleanup_relay_messages = AsyncMock()
        self.session_manager.ensure_relay_group = AsyncMock(return_value=("relay-as-a", "relay-as-b"))

    def _arrive(self, sent):
        """The message(s) Telegram creates at the destination: one, or a list for a list."""
        if isinstance(sent, list):
            return [self._arrive(0) for _ in sent]
        self._last_new_id += 1
        return SimpleNamespace(id=self._last_new_id)

    def _send_file(self, entity, file, **kwargs):
        by_reference = not isinstance(file[0] if isinstance(file, list) else file, str)
        if self.protected and by_reference:
            raise errors.ChatForwardsRestrictedError(request=None)
        return self._arrive(file)

    def _forward_to_relay(self, relay, ids, source):
        if self.protected:
            raise errors.ChatForwardsRestrictedError(request=None)
        originals = {msg.id: msg for msg in self.messages}
        forwarded = []
        for msg_id in ids if isinstance(ids, list) else [ids]:
            original = originals[msg_id]
            forwarded.append(message(msg_id + 9000, original.message, media=original.media))
        self.relay_messages += forwarded
        return forwarded if isinstance(ids, list) else forwarded[0]

    def _dest_iter_messages(self, chat, **kwargs):
        relayed = isinstance(chat, str) and chat.startswith("relay")
        return self._history(self.relay_messages if relayed else self.messages, chat, **kwargs)

    async def _no_dialogs(self, *args, **kwargs):
        for dialog in ():
            yield dialog

    async def _dest_get_entity(self, chat_id):
        if chat_id == SOURCE_CHAT_ID and not self.dest_sees_source:
            raise ValueError("Cannot find any entity corresponding to the source chat")
        return "dest-entity"

    def _iter_messages(self, chat, **kwargs):
        return self._history(self.messages, chat, **kwargs)

    async def _history(
        self,
        messages: list[Message],
        chat,
        *,
        offset_date: datetime | None = None,
        offset_id: int = 0,
        min_id: int = 0,
        max_id: int = 0,
        limit: int | None = None,
        **kwargs,
    ):
        """Newest to oldest, like Telegram. All bounds are exclusive, as in Telethon."""
        self.reads.append(
            {
                "offset_date": offset_date,
                "offset_id": offset_id,
                "min_id": min_id,
                "max_id": max_id,
                "limit": limit,
                **kwargs,
            }
        )
        yielded = 0
        oldest_first = bool(kwargs.get("reverse"))
        for msg in sorted(messages, key=lambda m: m.id, reverse=not oldest_first):
            if limit is not None and yielded >= limit:
                return
            if offset_date is not None and msg.date >= offset_date:
                continue
            if offset_id and msg.id >= offset_id:
                continue
            if max_id and msg.id >= max_id:
                continue
            if min_id and msg.id <= min_id:
                continue
            yielded += 1
            yield msg

    @property
    def forwarded_ids(self) -> list[int]:
        return [call.args[1] for call in self.dest.forward_messages.call_args_list]

    @property
    def sent_texts(self) -> list[str]:
        return [call.args[1] for call in self.dest.send_message.call_args_list]


@dataclass
class TransferRun:
    engine: TransferEngine
    accounts: FakeAccounts
    events: list[dict]

    def events_of(self, kind: str) -> list[dict]:
        return [event["data"] for event in self.events if event["type"] == kind]


def start_engine(accounts: FakeAccounts, **engine_kwargs) -> TransferEngine:
    engine_kwargs.setdefault("persist_checkpoints", False)
    return TransferEngine(session_manager=accounts.session_manager, **engine_kwargs)


async def run_transfer(
    messages: list[Message],
    accounts: FakeAccounts | None = None,
    engine: TransferEngine | None = None,
    owner_user_id: int | None = None,
    **config,
) -> TransferRun:
    """Run one job to its end and return the engine, the fakes and every event it broadcast.

    *owner_user_id* is the hosted user the job belongs to (``None``: single-user mode).
    """
    accounts = accounts or FakeAccounts(messages)
    engine = engine or start_engine(accounts)
    events: list[dict] = []
    original = engine._broadcast_sync

    def record(event_type: str, data: dict) -> None:
        events.append({"type": event_type, "data": dict(data)})
        original(event_type, data)

    engine._broadcast_sync = record
    config.setdefault("source_chat_id", SOURCE_CHAT_ID)
    config.setdefault("mode", "forward")
    await engine.start(TransferJobCreate(**config), owner_user_id=owner_user_id)
    await engine._task
    return TransferRun(engine=engine, accounts=accounts, events=events)
