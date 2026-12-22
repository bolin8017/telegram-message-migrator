"""The list of chats an account can transfer from or to."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from telethon.tl import types

from app.routes import chats


@pytest.fixture(autouse=True)
def single_user(monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")


def _channel(**flags) -> types.Channel:
    return types.Channel(id=1, title="", photo=types.ChatPhotoEmpty(), date=None, **flags)


def _group() -> types.Chat:
    return types.Chat(id=1, title="", photo=types.ChatPhotoEmpty(), participants_count=2, date=None, version=1)


async def _list(entities: list) -> list[dict]:
    """What the endpoint answers for an account whose dialogs are with *entities*, titled "Chat <n>"."""

    async def iter_dialogs(limit=None):
        for number, entity in enumerate(entities[:limit]):
            yield SimpleNamespace(
                id=number, title=f"Chat {number}", entity=entity, unread_count=0, date=datetime(2026, 1, 1, tzinfo=UTC)
            )

    client = MagicMock(iter_dialogs=iter_dialogs)
    application = FastAPI()
    application.include_router(chats.router)
    application.state.session_manager = MagicMock(
        get_client=MagicMock(return_value=client),
        is_authorized=AsyncMock(return_value=True),
        relay_chat_id=AsyncMock(return_value=None),
    )
    async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test") as http:
        return (await http.get("/api/chats/account_a")).json()["chats"]


async def test_every_chat_is_listed():
    listed = await _list([_group()] * 230)

    assert [chat["title"] for chat in listed] == [f"Chat {number}" for number in range(230)]


async def test_a_channel_can_only_be_posted_in_by_its_admins():
    rights = types.ChatAdminRights(post_messages=True)
    listed = await _list(
        [
            _channel(broadcast=True),
            _channel(broadcast=True, creator=True),
            _channel(broadcast=True, admin_rights=rights),
            _channel(broadcast=True, admin_rights=types.ChatAdminRights(ban_users=True)),
            _channel(megagroup=True),
            _group(),
        ]
    )

    assert [chat["can_post"] for chat in listed] == [False, True, True, False, True, True]


async def test_the_own_saved_messages_are_marked():
    listed = await _list([types.User(id=1, is_self=True, first_name="Ada"), types.User(id=2, first_name="Grace")])

    assert [(chat["title"], chat["is_self"]) for chat in listed] == [("Ada", True), ("Grace", False)]
