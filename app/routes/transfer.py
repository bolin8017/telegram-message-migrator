"""Transfer routes — JSON API for transfer jobs, progress, and history.

Supports both SINGLE_USER_MODE (global engine/session_manager on app.state) and
multi-user mode (per-user contexts via session_id cookie).
"""

import asyncio
import csv
import io
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from telethon import errors as tg_errors

from ..config import get_settings
from ..database import (
    close_interrupted_transfers,
    get_db,
    get_interrupted_group,
    get_interrupted_transfer,
    get_transfer_count,
    get_transfer_history,
    get_transfer_settings,
    get_unsent_messages,
    reopen_interrupted_transfers,
)
from ..entities import ChatNotFoundError, resolve_peer
from ..middleware import get_user_context, resolve_session_manager
from ..models import TargetType, TransferBatchCreate, TransferJobCreate
from ..rate_limiter import average_seconds_per_message
from ..telegram_client import AccountKey, opposite_account
from ..transfer_queue import QueuedChat

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/transfer", tags=["transfer"])

# Event types the progress stream forwards. An event the engine broadcasts but
# this set lacks never reaches the browser; tests/test_progress_stream.py
# compares the two.
_TRANSFER_EVENTS = frozenset(
    {
        "progress",
        "file_progress",
        "job_completed",
        "job_failed",
        "job_cancelled",
        "job_paused",
        "job_resumed",
        "rate_limited",
        "daily_cap",
        "auto_paused",
        "auth_expired",
        "message_transferred",
        "message_skipped",
        "message_failed",
    }
)


# ── Mode-aware helpers ────────────────────────────────────────────────


async def _get_engine(request: Request):
    """Get the caller's TransferEngine.

    Raises HTTPException(400) if the engine is not available (the session
    has no logged-in account yet).
    """
    engine = (await get_user_context(request)).engine
    if engine is None:
        raise HTTPException(400, "Transfer engine not available. Please re-login.")
    return engine


async def _owner(request: Request) -> int | None:
    """Whose job records the caller reads and writes: the hosted user, or None on a single-user instance."""
    if get_settings().single_user_mode:
        return None
    return (await get_user_context(request)).user_id


# ── Job lifecycle ─────────────────────────────────────────────────────


async def _authorized_session_manager(request: Request, source_account: AccountKey):
    """The caller's SessionManager, once both accounts are known to be logged in."""
    sm = await resolve_session_manager(request)
    target_account = opposite_account(source_account)
    if not await sm.is_authorized(source_account):
        raise HTTPException(400, f"Source account ({source_account}) not logged in")
    if not await sm.is_authorized(target_account):
        raise HTTPException(400, f"Target account ({target_account}) not logged in")
    return sm


async def _refuse_while_busy(request: Request) -> None:
    ctx = await get_user_context(request)
    if ctx.engine.is_running or (ctx.queue is not None and ctx.queue.is_running):
        raise HTTPException(409, "A transfer is already in progress")


@router.post("/jobs")
async def create_job(request: Request, config: TransferJobCreate):
    """Create and start a new transfer job."""
    await _authorized_session_manager(request, config.source_account)
    engine = await _get_engine(request)
    await _refuse_while_busy(request)

    try:
        job_id = await engine.start(config, owner_user_id=await _owner(request))
    except RuntimeError as e:
        raise HTTPException(409, str(e))

    return {"job_id": job_id}


@router.get("/progress/{job_id}")
async def progress_sse(request: Request, job_id: str):
    """SSE endpoint for real-time transfer progress."""
    engine = await _get_engine(request)
    if not engine or engine.job_id != job_id:
        raise HTTPException(403, "Not your job")

    queue = engine.subscribe()

    async def event_stream():
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30.0)
                    event_type = msg["type"]
                    if event_type not in _TRANSFER_EVENTS:
                        logger.debug("Dropping unknown SSE event type: %s", event_type)
                        continue
                    yield f"event: {event_type}\ndata: {json.dumps(msg['data'])}\n\n"
                    if event_type in ("job_completed", "job_failed", "job_cancelled"):
                        break
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            engine.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/jobs/pause")
async def pause_job(request: Request):
    """Pause the running transfer."""
    engine = await _get_engine(request)
    engine.pause()
    return {"status": "paused"}


@router.post("/jobs/resume")
async def resume_job(request: Request):
    """Resume a paused transfer."""
    engine = await _get_engine(request)
    engine.resume()
    return {"status": "resumed"}


@router.post("/jobs/cancel")
async def cancel_job(request: Request):
    """Cancel the running transfer."""
    engine = await _get_engine(request)
    engine.cancel()
    return {"status": "cancelled"}


@router.get("/status")
async def get_status(request: Request):
    """Get current engine status (JSON)."""
    engine = await _get_engine(request)
    queue = (await get_user_context(request)).queue
    busy = engine.is_running or (queue is not None and queue.is_running)
    return {
        "job_id": engine.job_id,
        "status": engine.status.value if engine.status else "idle",
        "progress": engine.progress.model_dump() if engine.progress else None,
        "interrupted": None if busy else await _interrupted_job(request),
    }


# ── Several chats, one after another ─────────────────────────────────


async def _get_queue(request: Request):
    queue = (await get_user_context(request)).queue
    if queue is None:
        raise HTTPException(400, "Transfer engine not available. Please re-login.")
    return queue


async def _chat_titles(client, chat_ids: list[int]) -> dict[int, str]:
    """Titles of the chats with these ids; an id the account has no chat with is missing from the result.

    One read of the chat list, which also teaches a session restored after a
    restart the access hashes of all of them (see entities.py).
    """
    from .chats import _dialog_to_chat

    wanted = set(chat_ids)
    titles: dict[int, str] = {}
    async for dialog in client.iter_dialogs():
        if dialog.id in wanted:
            titles[dialog.id] = _dialog_to_chat(dialog).title
            if len(titles) == len(wanted):
                break
    return titles


@router.post("/batches")
async def create_batch(request: Request, batch: TransferBatchCreate):
    """Transfer several chats one after another, with the same settings."""
    sm = await _authorized_session_manager(request, batch.source_account)
    queue = await _get_queue(request)
    await _refuse_while_busy(request)

    chat_ids = list(dict.fromkeys(batch.source_chat_ids))
    titles = await _chat_titles(sm.get_client(batch.source_account), chat_ids)
    if len(titles) != len(chat_ids):
        raise HTTPException(404, "Chat not found.")

    settings = batch.model_dump(exclude={"source_chat_ids"})
    own_id = await sm.get_account_id(batch.source_account)
    chats = []
    for chat_id in chat_ids:
        config = TransferJobCreate(source_chat_id=chat_id, **settings)
        if chat_id == own_id and config.target_type == TargetType.new_chat:
            config.target_type = TargetType.saved_messages  # the match for one's own Saved Messages
        chats.append(QueuedChat(config=config, title=titles[chat_id]))

    try:
        batch_id = await queue.start(chats, owner_user_id=await _owner(request))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"batch_id": batch_id}


@router.get("/queue")
async def get_queue(request: Request):
    """The chats of the current (or last) batch and how far each one is."""
    return (await _get_queue(request)).snapshot()


@router.post("/queue/cancel")
async def cancel_queue(request: Request):
    """Stop the chat being transferred and drop the ones after it.

    To stop only the current chat and go on with the next, cancel the job.
    """
    (await _get_queue(request)).cancel()
    return {"status": "cancelled"}


@router.delete("/queue/{job_id}")
async def remove_from_queue(request: Request, job_id: str):
    """Take a chat that is still waiting out of the queue."""
    if not await (await _get_queue(request)).remove(job_id):
        raise HTTPException(404, "This chat is not waiting in the queue")
    return {"status": "removed"}


# ── Jobs cut short by a server restart ───────────────────────────────


async def _interrupted_job(request: Request) -> dict | None:
    """The caller's most recent interrupted job or queue, as the dashboard shows it."""
    owner = await _owner(request)
    db = await get_db()
    try:
        row = await get_interrupted_transfer(db, owner)
        if row is None:
            return None
        chats_left = len(await get_interrupted_group(db, row["id"], owner))
    finally:
        await db.close()
    return {
        "job_id": row["id"],
        "source_chat_id": row["source_chat_id"],
        "mode": row["mode"],
        "transferred_count": row["transferred_count"],
        "total_messages": row["total_messages"],
        "interrupted_at": row["updated_at"],
        # Set for a queue: how many of its chats are not finished.
        "chats_left": chats_left if row["batch_id"] is not None else None,
    }


async def _settings_for_same_accounts(sm, rows: list[dict]) -> list[TransferJobCreate]:
    """The recorded settings of these jobs, if the Telegram accounts they ran with are logged in.

    The records of what was transferred are only valid for those accounts.
    """
    configs = [TransferJobCreate.model_validate_json(row["config_json"]) for row in rows]
    source_account = configs[0].source_account
    target_account = opposite_account(source_account)
    for account in (source_account, target_account):
        if not await sm.is_authorized(account):
            raise HTTPException(400, f"Account ({account}) not logged in")
    if rows[0]["source_account_id"] is not None and (
        await sm.get_account_id(source_account) != rows[0]["source_account_id"]
        or await sm.get_account_id(target_account) != rows[0]["dest_account_id"]
    ):
        raise HTTPException(
            409, "This transfer was started with different Telegram accounts than the ones logged in now"
        )
    return configs


async def _start_again(request: Request, sm, configs: list[TransferJobCreate], *, as_queue: bool) -> dict:
    """Start jobs with recorded settings; what was already transferred is skipped."""
    owner = await _owner(request)
    if not as_queue:
        return {"job_id": await (await _get_engine(request)).start(configs[0], owner_user_id=owner)}
    chat_ids = [config.source_chat_id for config in configs]
    titles = await _chat_titles(sm.get_client(configs[0].source_account), chat_ids)
    chats = [QueuedChat(config=config, title=titles.get(config.source_chat_id, "")) for config in configs]
    return {"batch_id": await (await _get_queue(request)).start(chats, owner_user_id=owner)}


@router.post("/interrupted/{job_id}/continue")
async def continue_interrupted_job(request: Request, job_id: str):
    """Start an interrupted job again with its settings; it skips what was already transferred.

    A job of a queue brings the rest of the queue with it.
    """
    sm = await resolve_session_manager(request)
    owner = await _owner(request)
    await _refuse_while_busy(request)

    db = await get_db()
    try:
        rows = await get_interrupted_group(db, job_id, owner)
        if not rows:
            raise HTTPException(404, "No interrupted transfer with this id")
        configs = await _settings_for_same_accounts(sm, rows)

        ids = [row["id"] for row in rows]
        if not await close_interrupted_transfers(db, ids, owner, "continued"):
            raise HTTPException(404, "No interrupted transfer with this id")
        try:
            return await _start_again(request, sm, configs, as_queue=rows[0]["batch_id"] is not None)
        except BaseException:
            await reopen_interrupted_transfers(db, ids)  # nothing started: leave it on offer
            raise
    finally:
        await db.close()


@router.post("/interrupted/{job_id}/discard")
async def discard_interrupted_job(request: Request, job_id: str):
    """Stop offering an interrupted job (or queue). Its record of what was transferred is kept."""
    owner = await _owner(request)
    db = await get_db()
    try:
        ids = [row["id"] for row in await get_interrupted_group(db, job_id, owner)]
        discarded = await close_interrupted_transfers(db, ids, owner, "cancelled")
    finally:
        await db.close()
    if not discarded:
        raise HTTPException(404, "No interrupted transfer with this id")
    return {"status": "discarded"}


# ── Estimation & target chats ────────────────────────────────────────


# The estimate reads at most this many messages. It is requested on every chat
# selection and date change, and Telethon inserts a one-second pause between
# requests for reads above 3000 messages.
_ESTIMATE_SCAN_LIMIT = 3000


def _pace() -> dict:
    """The speed a transfer runs at, so the UI can say how long one will take."""
    settings = get_settings()
    return {
        "daily_cap": settings.daily_message_cap,
        # A hosted session ends this many days after its last request, and its job with it.
        "session_days": None if settings.single_user_mode else settings.session_expiry_days,
        # A hosted job stops after this many messages (the engine's max_messages).
        "max_messages": None if settings.single_user_mode else settings.max_messages_per_job,
        "seconds_per_message": {
            "forward": round(average_seconds_per_message("forward"), 2),
            # Copy speed depends on how many messages carry files; this is the text-only pace.
            "copy": round(average_seconds_per_message("copy_text"), 2),
        },
    }


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@router.get("/estimate-count")
async def estimate_count(
    request: Request,
    source_chat_id: int,
    source_account: AccountKey = "account_a",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
):
    """Estimate how many messages a transfer would cover.

    Without a date range this is the chat's total, from one request. With a
    range, history is read from the end of the range backwards and the read
    stops at its start or after ``_ESTIMATE_SCAN_LIMIT`` messages, whichever
    comes first; ``capped`` says the count is then a lower bound.
    """
    sm = await resolve_session_manager(request)

    try:
        authorized = await asyncio.wait_for(sm.is_authorized(source_account), timeout=5.0)
    except (TimeoutError, OSError):
        authorized = False
    if not authorized:
        return {"count": 0, "error": "Not logged in"}

    client = sm.get_client(source_account)
    try:
        chat = await resolve_peer(client, source_chat_id)
        total_obj = await client.get_messages(chat, limit=0)
    except ChatNotFoundError:
        return {"count": 0, "error": "Invalid chat ID"}
    except (TimeoutError, OSError, tg_errors.RPCError) as e:
        logger.warning("Failed to get messages for chat %d: %s", source_chat_id, e)
        return {"count": 0, "error": "Failed to access chat"}
    total = total_obj.total if total_obj else 0

    dt_from, dt_to = _as_utc(date_from), _as_utc(date_to)
    if dt_from is None and dt_to is None:
        return {"count": total, "total": total, "capped": False, "pace": _pace()}

    # offset_date is an exclusive upper bound; a day later covers date_to's whole day.
    read_kwargs: dict = {"limit": _ESTIMATE_SCAN_LIMIT}
    if dt_to:
        read_kwargs["offset_date"] = dt_to + timedelta(days=1)
    count = scanned = 0
    reached_start = False
    try:
        async for msg in client.iter_messages(chat, **read_kwargs):
            scanned += 1
            if dt_from and msg.date and msg.date < dt_from:
                reached_start = True
                break
            if msg.action or (dt_to and msg.date and msg.date > dt_to):
                continue
            count += 1
    except (TimeoutError, OSError, tg_errors.RPCError) as e:
        logger.warning("Estimate read failed for chat %d: %s", source_chat_id, e)
        return {"count": count, "total": total, "capped": True, "pace": _pace()}

    # Stopped by the read limit rather than by the start of the range (or of the chat).
    capped = not reached_start and scanned >= _ESTIMATE_SCAN_LIMIT
    return {"count": count, "total": total, "capped": capped, "pace": _pace()}


@router.get("/target-chats")
async def target_chats(
    request: Request,
    target_account: AccountKey = "account_b",
):
    """List target account chats for target selection (JSON)."""
    from .chats import _dialog_to_chat

    sm = await resolve_session_manager(request)
    if not await sm.is_authorized(target_account):
        raise HTTPException(400, f"Target account ({target_account}) not logged in")

    client = sm.get_client(target_account)
    chats = []
    async for dialog in client.iter_dialogs(limit=100):
        chats.append(_dialog_to_chat(dialog).model_dump())

    return {"chats": chats}


# ── History ──────────────────────────────────────────────────────────

_HISTORY_PAGE = 20
_UNSENT_LIMIT = 500  # messages listed per job; the export has all of them


@router.get("/history")
async def transfer_history(request: Request, page: int = Query(1, ge=1)):
    """The caller's earlier transfers, newest first."""
    owner = await _owner(request)
    db = await get_db()
    try:
        total = await get_transfer_count(db, owner)
        jobs = await get_transfer_history(db, owner, limit=_HISTORY_PAGE, offset=(page - 1) * _HISTORY_PAGE)
    finally:
        await db.close()

    return {"jobs": jobs, "page": page, "total": total, "has_more": page * _HISTORY_PAGE < total}


@router.get("/history/{job_id}/unsent")
async def unsent_messages(request: Request, job_id: str):
    """The messages a job could not transfer, and why."""
    db = await get_db()
    try:
        if not await get_transfer_settings(db, job_id, await _owner(request)):
            raise HTTPException(404, "No transfer with this id")
        rows = await get_unsent_messages(db, job_id, _UNSENT_LIMIT + 1)
    finally:
        await db.close()
    return {
        "messages": [
            {"message_id": row["source_msg_id"], "status": row["status"], "reason": row["error"]}
            for row in rows[:_UNSENT_LIMIT]
        ],
        "has_more": len(rows) > _UNSENT_LIMIT,
    }


@router.post("/history/{job_id}/repeat")
async def repeat_job(request: Request, job_id: str, whole_batch: bool = False):
    """Run an earlier transfer again: it sends what is new, and what could not be sent then.

    With *whole_batch*, every chat that was transferred together with this one.
    """
    sm = await resolve_session_manager(request)
    await _refuse_while_busy(request)
    db = await get_db()
    try:
        rows = await get_transfer_settings(db, job_id, await _owner(request), whole_batch=whole_batch)
    finally:
        await db.close()
    if not rows:
        raise HTTPException(404, "No transfer with this id")
    configs = await _settings_for_same_accounts(sm, rows)
    return await _start_again(request, sm, configs, as_queue=whole_batch and rows[0]["batch_id"] is not None)


@router.get("/history/{job_id}/export")
async def export_job(request: Request, job_id: str, fmt: Literal["csv", "json"] = "csv"):
    """Export a transfer's message log (ids and outcomes, no content) as CSV or JSON."""
    db = await get_db()
    try:
        if not await get_transfer_settings(db, job_id, await _owner(request)):
            raise HTTPException(404, "No transfer with this id")
        cursor = await db.execute(
            """SELECT source_msg_id, dest_msg_id, status, error, created_at
               FROM messages WHERE transfer_id = ? ORDER BY source_msg_id""",
            (job_id,),
        )
        rows = await cursor.fetchall()
    finally:
        await db.close()

    records = [dict(r) for r in rows]
    if fmt == "json":
        return Response(
            json.dumps(records, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="transfer_{job_id}.json"'},
        )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["source_msg_id", "dest_msg_id", "status", "error", "created_at"])
    writer.writeheader()
    writer.writerows(records)
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="transfer_{job_id}.csv"'},
    )
