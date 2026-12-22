"""Chat routes — JSON API for listing dialogs and messages.

Supports both SINGLE_USER_MODE (global SessionManager on app.state) and
multi-user mode (per-user contexts via session_id cookie).
"""

import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Request
from telethon.tl import types

from ..entities import ChatNotFoundError, resolve_chat, resolve_peer
from ..middleware import resolve_session_manager
from ..models import ChatInfo, ChatListResponse, MessageInfo, MessageListResponse
from ..telegram_client import AccountKey

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chats", tags=["chats"])


# ── Pure helper functions ─────────────────────────────────────────────


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _classify_entity(entity) -> str:
    if isinstance(entity, types.User):
        return "user"
    if isinstance(entity, types.Channel):
        return "supergroup" if entity.megagroup else "channel"
    if isinstance(entity, types.Chat):
        return "group"
    return "user"


def _dialog_to_chat(dialog) -> ChatInfo:
    entity = dialog.entity
    title = dialog.title or ""
    if isinstance(entity, types.User):
        title = f"{entity.first_name or ''} {entity.last_name or ''}".strip() or title
    return ChatInfo(
        id=dialog.id,
        title=title,
        type=_classify_entity(entity),
        unread_count=dialog.unread_count or 0,
        last_message_date=dialog.date,
    )


def _msg_to_info(msg) -> MessageInfo:
    sender_name = ""
    if msg.sender:
        if isinstance(msg.sender, types.User):
            sender_name = f"{msg.sender.first_name or ''} {msg.sender.last_name or ''}".strip()
        else:
            sender_name = getattr(msg.sender, "title", "")

    media_type = None
    media_filename = None
    media_size = None
    has_media = msg.media is not None

    if has_media:
        if msg.photo:
            media_type = "photo"
        elif msg.video:
            media_type = "video"
        elif msg.voice:
            media_type = "voice"
        elif msg.audio:
            media_type = "audio"
        elif msg.sticker:
            media_type = "sticker"
        elif msg.gif:
            media_type = "animation"
        elif msg.video_note:
            media_type = "video_note"
        elif msg.document:
            media_type = "document"

        if msg.file:
            media_filename = msg.file.name
            media_size = msg.file.size

    return MessageInfo(
        id=msg.id,
        date=msg.date,
        sender_name=sender_name,
        text=msg.text,
        media_type=media_type,
        media_filename=media_filename,
        media_size=media_size,
        has_media=has_media,
        reply_to_msg_id=msg.reply_to.reply_to_msg_id if msg.reply_to else None,
    )


async def _peer_or_404(client, chat_id: int):
    try:
        return await resolve_peer(client, chat_id)
    except ChatNotFoundError as e:
        raise HTTPException(status_code=404, detail="Chat not found.") from e


# ── Endpoints ─────────────────────────────────────────


@router.get("/{account}", response_model=ChatListResponse)
async def list_chats(
    request: Request,
    account: AccountKey,
    limit: int = 50,
    offset: int = 0,
    search: str = "",
    sort: str = "recent",
):
    """List dialogs for the given account, returns JSON."""
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")

    # Fetch more than needed when searching (search is client-side filter)
    fetch_limit = limit + offset + (200 if search else 0)
    relay_chat_id = await sm.relay_chat_id()  # this tool's own group, nothing to transfer
    all_chats: list[ChatInfo] = []
    async for dialog in client.iter_dialogs(limit=fetch_limit):
        if dialog.id == relay_chat_id:
            continue
        info = _dialog_to_chat(dialog)
        if search and search.lower() not in info.title.lower():
            continue
        all_chats.append(info)

    # Sort
    if sort == "name":
        all_chats.sort(key=lambda c: c.title.lower())
    elif sort == "unread":
        all_chats.sort(key=lambda c: c.unread_count, reverse=True)
    # "recent" is default order from Telegram

    total = len(all_chats)
    chats = all_chats[offset : offset + limit]
    has_more = offset + limit < total

    return ChatListResponse(chats=chats, has_more=has_more)


@router.get("/{account}/titles")
async def chat_titles(request: Request, account: AccountKey) -> dict[int, str]:
    """The title of every chat of the account by id. Job records hold ids only, so the history needs it."""
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")
    return {dialog.id: _dialog_to_chat(dialog).title async for dialog in client.iter_dialogs()}


@router.get("/{account}/{chat_id}/messages", response_model=MessageListResponse)
async def list_messages(
    request: Request,
    account: AccountKey,
    chat_id: int,
    limit: int = 50,
    offset_id: int = 0,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
):
    """Get messages from a chat, returns JSON."""
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")

    chat = await _peer_or_404(client, chat_id)
    dt_from = _as_utc(date_from)
    dt_to = _as_utc(date_to)

    kwargs: dict = {"limit": limit}
    if offset_id:
        kwargs["offset_id"] = offset_id
    if dt_to:
        # offset_date is an exclusive upper bound: start reading at the end of the range.
        kwargs["offset_date"] = dt_to

    messages: list[MessageInfo] = []

    async for msg in client.iter_messages(chat, **kwargs):
        if msg.action:
            continue  # skip service messages
        if dt_to and msg.date and msg.date > dt_to:
            continue
        if dt_from and msg.date and msg.date < dt_from:
            break  # messages are ordered newest→oldest, so stop here
        messages.append(_msg_to_info(msg))

    has_more = len(messages) == limit

    return MessageListResponse(messages=messages, has_more=has_more)


def _zone(tz: str) -> ZoneInfo:
    """The time zone the user sees dates in (an IANA name from the browser)."""
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=422, detail=f"Unknown time zone: {tz}")


def _local_day(moment: datetime, zone: ZoneInfo) -> str:
    return moment.astimezone(zone).strftime("%Y-%m-%d")


@router.get("/{account}/{chat_id}/date-range")
async def chat_date_range(request: Request, account: AccountKey, chat_id: int, tz: str = "UTC"):
    """Get the first and last day (in the user's time zone) and total message count for a chat."""
    import asyncio

    zone = _zone(tz)
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")

    chat = await _peer_or_404(client, chat_id)

    # Total count (1 RPC, returns .total without fetching messages)
    total_obj = await client.get_messages(chat, limit=0)
    total = total_obj.total if total_obj else 0

    # Latest message (1 RPC)
    latest = None
    async for msg in client.iter_messages(chat, limit=1):
        latest = _local_day(msg.date, zone) if msg.date else None

    # Earliest message (1 RPC, with timeout protection for reverse=True bug)
    earliest = None
    try:
        async with asyncio.timeout(10.0):
            async for msg in client.iter_messages(chat, limit=1, reverse=True):
                earliest = _local_day(msg.date, zone) if msg.date else None
                break
    except TimeoutError:
        logger.debug("Earliest message lookup timed out for chat %d", chat_id)

    return {"earliest": earliest, "latest": latest, "total": total}


@router.get("/{account}/{chat_id}/message-dates")
async def message_dates(
    request: Request,
    account: AccountKey,
    chat_id: int,
    year: int,
    month: int,
    tz: str = "UTC",
):
    """Days of a month that have messages, counted in the user's time zone (cached).

    The calendar only lets these days be picked, so they must be the days the
    user sees in Telegram: a message at 02:00 on the 15th in Taipei is still
    the 14th in UTC.
    """
    from ..database import get_cached_message_dates, get_db, set_cached_message_dates

    zone = _zone(tz)
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")

    # The cache is keyed by the Telegram account that read the dates, never by
    # the slot name: different users' accounts can share a chat id.
    account_id = await sm.get_account_id(account)
    if account_id is None:
        raise HTTPException(status_code=401, detail="Not logged in.")
    owner = str(account_id)

    # Check cache first
    db = await get_db()
    try:
        cached = await get_cached_message_dates(db, owner, chat_id, year, month, tz)
        if cached is not None:
            return {"dates": cached}

        # Cache miss — scan the month, whose first and last instants depend on the zone.
        start = datetime(year, month, 1, tzinfo=zone)
        end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=zone)  # first instant of the next month

        chat = await _peer_or_404(client, chat_id)
        dates_set: set[str] = set()
        # offset_date is an exclusive upper bound.
        async for msg in client.iter_messages(chat, offset_date=end, limit=None):
            if msg.date and msg.date < start:
                break  # past the month boundary, stop
            if msg.date and msg.date < end and not msg.action:
                dates_set.add(_local_day(msg.date, zone))

        dates = sorted(dates_set)
        await set_cached_message_dates(db, owner, chat_id, year, month, tz, dates)
        return {"dates": dates}
    finally:
        await db.close()


@router.get("/{account}/{chat_id}/info")
async def chat_info(request: Request, account: AccountKey, chat_id: int):
    """Get chat details (JSON)."""
    sm = await resolve_session_manager(request)
    client = sm.get_client(account)
    if not await sm.is_authorized(account):
        raise HTTPException(status_code=401, detail="Not logged in.")
    try:
        entity = await resolve_chat(client, chat_id)
    except ChatNotFoundError as e:
        raise HTTPException(status_code=404, detail="Chat not found.") from e
    title = getattr(entity, "title", None)
    if isinstance(entity, types.User):
        title = f"{entity.first_name or ''} {entity.last_name or ''}".strip()
    return {
        "id": chat_id,
        "title": title,
        "type": _classify_entity(entity),
    }
