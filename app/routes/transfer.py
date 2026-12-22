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

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from telethon import errors as tg_errors

from ..config import get_settings
from ..database import (
    close_interrupted_transfer,
    get_db,
    get_interrupted_transfer,
    get_interrupted_transfer_by_id,
    get_transfer_count,
    get_transfer_history,
)
from ..entities import ChatNotFoundError, resolve_peer
from ..middleware import get_user_context, resolve_session_manager
from ..models import TransferJobCreate
from ..rate_limiter import average_seconds_per_message
from ..telegram_client import AccountKey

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


@router.post("/jobs")
async def create_job(request: Request, config: TransferJobCreate):
    """Create and start a new transfer job."""
    sm = await resolve_session_manager(request)
    from ..telegram_client import opposite_account

    source_account = config.source_account
    target_account = opposite_account(source_account)
    if not await sm.is_authorized(source_account):
        raise HTTPException(400, f"Source account ({source_account}) not logged in")
    if not await sm.is_authorized(target_account):
        raise HTTPException(400, f"Target account ({target_account}) not logged in")

    engine = await _get_engine(request)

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
    return {
        "job_id": engine.job_id,
        "status": engine.status.value if engine.status else "idle",
        "progress": engine.progress.model_dump() if engine.progress else None,
        "interrupted": None if engine.is_running else await _interrupted_job(request),
    }


# ── Jobs cut short by a server restart ───────────────────────────────


async def _interrupted_job(request: Request) -> dict | None:
    """The caller's most recent interrupted job, as the dashboard shows it."""
    db = await get_db()
    try:
        row = await get_interrupted_transfer(db, await _owner(request))
    finally:
        await db.close()
    if row is None:
        return None
    return {
        "job_id": row["id"],
        "source_chat_id": row["source_chat_id"],
        "mode": row["mode"],
        "transferred_count": row["transferred_count"],
        "total_messages": row["total_messages"],
        "interrupted_at": row["updated_at"],
    }


@router.post("/interrupted/{job_id}/continue")
async def continue_interrupted_job(request: Request, job_id: str):
    """Start a new job with an interrupted job's settings; it skips what was already transferred."""
    from ..telegram_client import opposite_account

    sm = await resolve_session_manager(request)
    engine = await _get_engine(request)
    owner = await _owner(request)
    if engine.is_running:
        raise HTTPException(409, "A transfer is already in progress")

    db = await get_db()
    try:
        row = await get_interrupted_transfer_by_id(db, job_id, owner)
        if row is None:
            raise HTTPException(404, "No interrupted transfer with this id")
        config = TransferJobCreate.model_validate_json(row["config_json"])

        source_account = config.source_account
        target_account = opposite_account(source_account)
        for account in (source_account, target_account):
            if not await sm.is_authorized(account):
                raise HTTPException(400, f"Account ({account}) not logged in")
        # The job's records are only valid for the Telegram accounts it ran with.
        if row["source_account_id"] is not None and (
            await sm.get_account_id(source_account) != row["source_account_id"]
            or await sm.get_account_id(target_account) != row["dest_account_id"]
        ):
            raise HTTPException(
                409, "This transfer was started with different Telegram accounts than the ones logged in now"
            )

        if not await close_interrupted_transfer(db, job_id, owner, "continued"):
            raise HTTPException(404, "No interrupted transfer with this id")
        try:
            new_job_id = await engine.start(config, owner_user_id=owner)
        except BaseException:
            # The new job did not start: leave the old one on offer.
            await db.execute("UPDATE transfers SET status = 'interrupted' WHERE id = ?", (job_id,))
            await db.commit()
            raise
    finally:
        await db.close()

    return {"job_id": new_job_id}


@router.post("/interrupted/{job_id}/discard")
async def discard_interrupted_job(request: Request, job_id: str):
    """Stop offering an interrupted job. Its record of what was transferred is kept."""
    db = await get_db()
    try:
        discarded = await close_interrupted_transfer(db, job_id, await _owner(request), "cancelled")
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


# ── History (SINGLE_USER_MODE only) ──────────────────────────────────


@router.get("/history")
async def transfer_history(request: Request, page: int = 1):
    """Show transfer history (only available in single-user mode)."""
    s = get_settings()
    if not s.single_user_mode:
        raise HTTPException(404, "History not available in multi-user mode")

    per_page = 20
    db = await get_db()
    try:
        total = await get_transfer_count(db)
        jobs = await get_transfer_history(db, limit=per_page, offset=(page - 1) * per_page)
    finally:
        await db.close()

    return {
        "jobs": jobs,
        "page": page,
        "total": total,
        "has_more": page * per_page < total,
    }


@router.get("/history/{job_id}/export")
async def export_job(request: Request, job_id: str, fmt: str = "csv"):
    """Export transfer message log as CSV or JSON (only available in single-user mode)."""
    s = get_settings()
    if not s.single_user_mode:
        raise HTTPException(404, "Export not available in multi-user mode")

    db = await get_db()
    try:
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
