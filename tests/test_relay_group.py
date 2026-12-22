from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from telethon import errors
from telethon.tl import types

from app.database import (
    delete_relay_group_record,
    get_relay_group,
    save_relay_group,
)
from app.telegram_client import SessionManager


@pytest.fixture
async def db(tmp_path):
    db_path = tmp_path / "test.db"
    conn = await aiosqlite.connect(db_path)
    conn.row_factory = aiosqlite.Row
    await conn.executescript(
        """CREATE TABLE IF NOT EXISTS relay_groups (
            user_token TEXT PRIMARY KEY,
            group_id INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );"""
    )
    await conn.commit()
    yield conn
    await conn.close()


@pytest.mark.asyncio
async def test_save_and_get_relay_group(db):
    await save_relay_group(db, "token123", 987654)
    result = await get_relay_group(db, "token123")
    assert result is not None
    assert result["group_id"] == 987654


@pytest.mark.asyncio
async def test_get_relay_group_not_found(db):
    result = await get_relay_group(db, "nonexistent")
    assert result is None


@pytest.mark.asyncio
async def test_delete_relay_group_record(db):
    await save_relay_group(db, "token123", 987654)
    await delete_relay_group_record(db, "token123")
    result = await get_relay_group(db, "token123")
    assert result is None


@pytest.mark.asyncio
async def test_save_relay_group_upsert(db):
    await save_relay_group(db, "token123", 111)
    await save_relay_group(db, "token123", 222)
    result = await get_relay_group(db, "token123")
    assert result["group_id"] == 222


# ---------------------------------------------------------------------------
# SessionManager relay group lifecycle
#
# The relay group belongs to a pair of Telegram accounts. A SessionManager
# finds it again by that pair, so a restart (a new SessionManager for the
# same two accounts) reuses the group instead of creating another one.
# ---------------------------------------------------------------------------


class _Telegram:
    """Just enough of Telegram to create, join, look up and delete relay groups."""

    def __init__(self) -> None:
        self.created: list[int] = []
        self.deleted: list[int] = []
        self.unreachable: set[int] = set()
        self.members: dict[int, set[int]] = {}  # by group
        self.refuse_to_join: Exception | None = None

    def client(self, user_id: int) -> MagicMock:
        client = MagicMock()
        client.is_connected = MagicMock(return_value=True)
        client.is_user_authorized = AsyncMock(return_value=True)
        client.get_me = AsyncMock(return_value=MagicMock(user_id=user_id))

        async def get_entity(peer):
            group_id = peer.channel_id
            if group_id in self.unreachable or group_id in self.deleted:
                return types.ChannelForbidden(id=group_id, access_hash=1, title="TMM Relay")
            if user_id not in self.members[group_id]:
                raise ValueError("Cannot find any entity")
            return f"group-{group_id}-as-{user_id}"

        async def call(request):
            name = type(request).__name__
            if name == "CreateChannelRequest":
                group_id = 5000 + len(self.created)
                self.created.append(group_id)
                self.members[group_id] = {user_id}
                return MagicMock(chats=[MagicMock(id=group_id)])
            if name == "ExportChatInviteRequest":
                return MagicMock(link=f"https://t.me/+{request.peer.split('-')[1]}")
            if name == "ImportChatInviteRequest":
                if self.refuse_to_join:
                    raise self.refuse_to_join
                self.members[int(request.hash)].add(user_id)
            if name == "DeleteChannelRequest":
                self.deleted.append(int(request.channel.split("-")[1]))
            return MagicMock()

        async def iter_dialogs(*args, **kwargs):
            for dialog in ():  # nothing the lookup above does not know
                yield dialog

        client.get_entity = AsyncMock(side_effect=get_entity)
        client.iter_dialogs = iter_dialogs
        client.side_effect = call  # `await client(request)`
        client.__call__ = AsyncMock(side_effect=call)
        return client


def _manager(telegram: _Telegram, account_a: int = 111, account_b: int = 222) -> SessionManager:
    sm = SessionManager(api_id=99999, api_hash="test_hash")
    sm._clients["account_a"] = telegram.client(account_a)
    sm._clients["account_b"] = telegram.client(account_b)
    return sm


@pytest.fixture
async def relay_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "relay.db"))
    from app.database import init_db

    await init_db()


async def test_relay_group_is_created_once_and_cached(relay_db):
    telegram = _Telegram()
    sm = _manager(telegram)

    first = await sm.ensure_relay_group()
    second = await sm.ensure_relay_group()

    assert first == ("group-5000-as-111", "group-5000-as-222")
    assert second == first
    assert telegram.created == [5000]


async def test_a_new_session_manager_reuses_the_accounts_relay_group(relay_db):
    telegram = _Telegram()
    await _manager(telegram).ensure_relay_group()

    after_restart = await _manager(telegram).ensure_relay_group()

    assert after_restart == ("group-5000-as-111", "group-5000-as-222")
    assert telegram.created == [5000]


async def test_each_pair_of_accounts_has_its_own_relay_group(relay_db):
    telegram = _Telegram()

    await _manager(telegram, account_a=111, account_b=222).ensure_relay_group()
    await _manager(telegram, account_a=333, account_b=444).ensure_relay_group()

    assert telegram.created == [5000, 5001]


async def test_a_relay_group_that_is_gone_is_replaced(relay_db):
    telegram = _Telegram()
    await _manager(telegram).ensure_relay_group()
    telegram.unreachable.add(5000)

    replaced = await _manager(telegram).ensure_relay_group()

    assert replaced == ("group-5001-as-111", "group-5001-as-222")


async def test_a_group_the_other_account_could_not_join_is_not_created_again(relay_db):
    telegram = _Telegram()
    telegram.refuse_to_join = errors.ChannelsTooMuchError(request=None)
    sm = _manager(telegram)
    for _ in range(3):
        with pytest.raises(errors.ChannelsTooMuchError):
            await sm.ensure_relay_group()
    assert telegram.created == [5000]

    telegram.refuse_to_join = None  # the user has left some groups
    assert await sm.ensure_relay_group() == ("group-5000-as-111", "group-5000-as-222")
    assert telegram.created == [5000]


async def test_an_account_that_left_the_relay_group_joins_it_again(relay_db):
    telegram = _Telegram()
    await _manager(telegram).ensure_relay_group()
    telegram.members[5000].remove(222)

    assert await _manager(telegram).ensure_relay_group() == ("group-5000-as-111", "group-5000-as-222")
    assert telegram.created == [5000]


async def test_a_flood_wait_does_not_cost_the_relay_group(relay_db):
    telegram = _Telegram()
    await _manager(telegram).ensure_relay_group()
    sm = _manager(telegram)
    look_up = sm._clients["account_a"].get_entity
    sm._clients["account_a"].get_entity = AsyncMock(side_effect=errors.FloodWaitError(request=None, capture=30))
    with pytest.raises(errors.FloodWaitError):
        await sm.ensure_relay_group()

    sm._clients["account_a"].get_entity = look_up
    await sm.ensure_relay_group()
    assert telegram.created == [5000]


async def test_deleting_the_relay_group_forgets_it_everywhere(relay_db):
    telegram = _Telegram()
    sm = _manager(telegram)
    await sm.ensure_relay_group()

    await sm.delete_relay_group()
    await _manager(telegram).ensure_relay_group()

    assert telegram.deleted == [5000]
    assert sm.relay_group_id is None
    assert telegram.created == [5000, 5001]


async def test_relay_group_reports_when_it_was_created(relay_db):
    telegram = _Telegram()
    sm = _manager(telegram)

    assert await sm.relay_group_created_at() is None
    await sm.ensure_relay_group()

    assert (await sm.relay_group_created_at()).startswith("20")


async def test_cleanup_relay_messages_best_effort():
    sm = SessionManager(api_id=99999, api_hash="test_hash")
    sm._clients["account_a"] = MagicMock()
    sm._relay_group_id = 123456
    sm._relay_entity_a = MagicMock()

    sm._clients["account_a"].__call__ = AsyncMock(side_effect=Exception("API error"))
    await sm.cleanup_relay_messages([1, 2, 3])  # should not raise


async def test_the_relay_group_is_left_out_of_the_chat_list(relay_db):
    """It is this tool's own; "select all" must not transfer it."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from telethon import utils

    from app.routes import chats

    telegram = _Telegram()
    await _manager(telegram).ensure_relay_group()
    sm = _manager(telegram)  # after a restart: the group is known from the database only
    relay_id = utils.get_peer_id(types.PeerChannel(telegram.created[0]))

    async def iter_dialogs(*args, **kwargs):
        for chat_id, title in ((relay_id, "TMM Relay"), (7, "Family")):
            yield SimpleNamespace(id=chat_id, title=title, entity=types.ChatEmpty(1), unread_count=0, date=None)

    sm.get_client("account_a").iter_dialogs = iter_dialogs
    application = FastAPI()
    application.include_router(chats.router)
    application.state.session_manager = sm
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        listed = (await http.get("/api/chats/account_a")).json()["chats"]

    assert [chat["title"] for chat in listed] == ["Family"]
