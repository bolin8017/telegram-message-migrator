"""The "matching new chat" destination: a private group or channel made for the source chat.

| Source chat                    | Created in the destination account |
|--------------------------------|------------------------------------|
| channel                        | channel                            |
| supergroup, group, private chat| supergroup                         |
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from telethon import errors, utils
from telethon.tl import functions, types

from app.database import get_db, init_db
from app.models import LiveForwardStart, TransferJobCreate
from app.rate_limiter import RateLimiter

from .engine_harness import SOURCE_CHAT_ID, FakeAccounts, message, run_transfer, start_engine


@pytest.fixture(autouse=True)
async def engine_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "h")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("FLOOD_EXTRA_BUFFER", "0")
    await init_db()


@pytest.fixture(autouse=True)
def instant_rate_limits(monkeypatch):
    monkeypatch.setattr(RateLimiter, "acquire", AsyncMock())
    monkeypatch.setattr(RateLimiter, "batch_cooldown", AsyncMock(return_value=False))


class Destination:
    """The destination account's chats: creates channels, and forgets those that are deleted."""

    def __init__(self, accounts: FakeAccounts) -> None:
        self.created: list[types.Channel] = []
        self.requests: list[functions.channels.CreateChannelRequest] = []
        self.refusals: list[Exception] = []
        accounts.dest.side_effect = self._request
        accounts.dest.get_entity = AsyncMock(side_effect=self._get_entity)

    async def _request(self, request):
        assert isinstance(request, functions.channels.CreateChannelRequest)
        self.requests.append(request)
        if self.refusals:
            raise self.refusals.pop(0)
        chat = types.Channel(
            id=700 + len(self.created),
            title=request.title,
            photo=None,
            date=datetime.now(UTC),
            broadcast=request.broadcast,
            megagroup=request.megagroup,
            access_hash=1,
            creator=True,
        )
        self.created.append(chat)
        return SimpleNamespace(chats=[chat])

    async def _get_entity(self, chat_id):
        for chat in self.created:
            if utils.get_peer_id(chat) == chat_id:
                return chat
        if chat_id == SOURCE_CHAT_ID:
            return "source as seen by the destination"
        raise ValueError("unknown chat")


def _accounts(count: int = 2, **kwargs) -> tuple[FakeAccounts, Destination]:
    accounts = FakeAccounts([message(i, f"m{i}") for i in range(1, count + 1)], **kwargs)
    return accounts, Destination(accounts)


async def _run(accounts: FakeAccounts, **config):
    engine = start_engine(accounts, persist_checkpoints=True)
    return await run_transfer(accounts.messages, accounts, engine=engine, target_type="new_chat", **config)


def _destinations(accounts: FakeAccounts) -> list:
    return [call.args[0] for call in accounts.dest.forward_messages.call_args_list]


def _channel(**kwargs) -> types.Channel:
    return types.Channel(id=1, photo=None, date=None, **kwargs)


@pytest.mark.parametrize(
    ("source", "title", "becomes_channel"),
    [
        (_channel(title="News", broadcast=True), "News", True),
        (_channel(title="Club", megagroup=True), "Club", False),
        (types.User(id=1, first_name="Ada", last_name="Lovelace"), "Ada Lovelace", False),
        (types.User(id=1, first_name="Me", is_self=True), "Saved Messages", False),
        (types.User(id=1, deleted=True), "Telegram chat", False),
        (_channel(title="x" * 200, megagroup=True), "x" * 128, False),
    ],
    ids=["channel", "supergroup", "private chat", "own saved messages", "deleted account", "overlong title"],
)
async def test_the_new_chat_matches_the_source_chat(source, title, becomes_channel):
    accounts, destination = _accounts(source_entity=source)

    run = await _run(accounts)

    [request] = destination.requests
    assert request.title == title
    assert (request.broadcast, request.megagroup) == (becomes_channel, not becomes_channel)
    assert _destinations(accounts) == [destination.created[0]] * 2
    assert run.engine.progress.transferred_count == 2


async def test_a_later_job_goes_on_in_the_same_chat():
    accounts, destination = _accounts()
    await _run(accounts)
    accounts.messages.append(message(3, "new"))

    run = await _run(accounts)

    assert len(destination.created) == 1
    assert accounts.forwarded_ids == [1, 2, 3]
    assert run.engine.progress.already_transferred_count == 2


async def test_a_deleted_chat_is_made_again_and_filled_from_the_start():
    accounts, destination = _accounts()
    await _run(accounts)
    destination.created[0].id = 1  # no longer found under the recorded id

    await _run(accounts)

    assert len(destination.created) == 2
    assert accounts.forwarded_ids == [1, 2, 1, 2]


async def test_a_chat_the_account_was_removed_from_is_made_again():
    """Telegram answers with an object that says so, not with an error."""
    accounts, destination = _accounts()
    await _run(accounts)
    [chat] = destination.created
    destination.created[0] = types.ChannelForbidden(id=chat.id, access_hash=1, title=chat.title)

    run = await _run(accounts)

    assert len(destination.created) == 2
    assert run.engine.progress.transferred_count == 2


async def test_nothing_to_transfer_creates_nothing():
    accounts, destination = _accounts(0)

    run = await _run(accounts)

    assert run.engine.status.value == "completed"
    assert destination.requests == []


async def test_creating_chats_too_fast_is_waited_out():
    accounts, destination = _accounts()
    destination.refusals = [errors.FloodWaitError(request=None, capture=40000)]

    run = await _run(accounts)

    assert run.events_of("rate_limited") == [{"wait_seconds": 40000}]
    assert run.engine.progress.transferred_count == 2


def _connection_drops(accounts: FakeAccounts, destination: Destination, *, after_creating: bool) -> None:
    """The first request to create a chat loses its connection, before or after Telegram has served it."""
    create = accounts.dest.side_effect
    online = [True]
    drops = [True]

    async def request(req):
        if drops:
            drops.clear()
            online[0] = False
            if after_creating:
                await create(req)
            raise ConnectionError("Connection closed")
        return await create(req)

    async def connect():
        online[0] = True

    async def iter_dialogs(**kwargs):
        for chat in reversed(destination.created):
            yield SimpleNamespace(id=utils.get_peer_id(chat), entity=chat)

    accounts.dest.side_effect = request
    accounts.dest.is_connected = MagicMock(side_effect=lambda: online[0])
    accounts.dest.connect = AsyncMock(side_effect=connect)
    accounts.dest.disconnect = AsyncMock()
    accounts.dest.iter_dialogs = iter_dialogs


@pytest.mark.parametrize("after_creating", [False, True], ids=["before it was created", "before the answer came"])
async def test_a_connection_lost_while_creating_the_chat_leaves_one_chat(after_creating):
    accounts, destination = _accounts()
    _connection_drops(accounts, destination, after_creating=after_creating)

    run = await _run(accounts)

    assert run.engine.status.value == "completed"
    assert len(destination.created) == 1
    assert _destinations(accounts) == [destination.created[0]] * 2


async def test_a_chat_of_the_same_name_made_for_another_source_is_not_mistaken_for_the_lost_one():
    accounts, destination = _accounts()
    await _run(accounts)  # creates "src"
    other, _ = _accounts()
    other.source_entity = _channel(title="src", megagroup=True)
    other.dest.side_effect = accounts.dest.side_effect
    other.dest.get_entity = accounts.dest.get_entity
    destination.requests.clear()
    _connection_drops(other, destination, after_creating=False)

    await _run(other, source_chat_id=SOURCE_CHAT_ID + 1)

    assert len(destination.created) == 2
    assert _destinations(other) == [destination.created[1]] * 2


async def test_an_account_at_its_chat_limit_gets_told_so():
    accounts, destination = _accounts()
    destination.refusals = [errors.ChannelsTooMuchError(request=None)]

    run = await _run(accounts)

    assert run.events_of("job_failed")[0]["error"] == (
        "This account is in as many groups and channels as Telegram allows"
    )


async def test_a_cancel_while_the_chat_is_being_created_still_records_it():
    """Otherwise the next job would create a second one."""
    accounts, destination = _accounts()
    engine = start_engine(accounts, persist_checkpoints=True)
    create = accounts.dest.side_effect

    async def cancelled_meanwhile(request):
        engine.cancel()
        await asyncio.sleep(0)
        return await create(request)

    accounts.dest.side_effect = cancelled_meanwhile

    run = await run_transfer(accounts.messages, accounts, engine=engine, target_type="new_chat")

    db = await get_db()
    try:
        [row] = await (await db.execute("SELECT status, dest_chat_id FROM transfers")).fetchall()
    finally:
        await db.close()
    assert tuple(row) == ("cancelled", utils.get_peer_id(destination.created[0]))
    assert run.accounts.forwarded_ids == []


def test_live_forwarding_has_no_such_destination():
    assert TransferJobCreate(source_chat_id=1, target_type="new_chat").target_type == "new_chat"
    assert LiveForwardStart(source_chat_id=1, target_type="manual", target_chat_id=2).target_type == "manual"
    with pytest.raises(ValidationError):
        LiveForwardStart(source_chat_id=1, target_type="new_chat")


def test_a_chat_id_given_along_with_it_is_ignored():
    """It would be taken for the chat an earlier job created."""
    assert TransferJobCreate(source_chat_id=1, target_type="new_chat", target_chat_id=5).target_chat_id is None
