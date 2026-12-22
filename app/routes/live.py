"""Live forwarding routes — JSON API for live mode with user-scoped forwarder access.

Supports both SINGLE_USER_MODE (global live_forwarder/session_manager on app.state) and
multi-user mode (per-user contexts via session_id cookie).
"""

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..entities import ChatNotFoundError
from ..middleware import get_user_context, resolve_session_manager
from ..models import LiveForwardStart

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/live", tags=["live"])

_LIVE_EVENTS = frozenset(
    {
        "live_started",
        "live_stopped",
        "live_message",
        "live_error",
        "live_rate_limited",
    }
)


# ── Mode-aware helpers ────────────────────────────────────────────────


async def _get_live_forwarder(request: Request):
    """Get the caller's LiveForwarder.

    Raises HTTPException(400) if the forwarder is not available.
    """
    lf = (await get_user_context(request)).live_forwarder
    if lf is None:
        raise HTTPException(400, "Live forwarder not available. Please re-login.")
    return lf


# ── Live forwarding lifecycle ─────────────────────────────────────────


@router.post("/start")
async def start_live(request: Request, config: LiveForwardStart):
    """Start live forwarding."""
    sm = await resolve_session_manager(request)
    if not await sm.is_authorized("account_a"):
        raise HTTPException(400, "Account A not logged in")
    if not await sm.is_authorized("account_b"):
        raise HTTPException(400, "Account B not logged in")

    lf = await _get_live_forwarder(request)
    try:
        await lf.start(
            source_chat_id=config.source_chat_id,
            mode=config.mode,
            target_type=config.target_type,
            target_chat_id=config.target_chat_id,
            include_text=config.include_text,
            include_media=config.include_media,
            keyword_whitelist=config.keyword_whitelist,
            keyword_blacklist=config.keyword_blacklist,
        )
    except ChatNotFoundError as e:
        raise HTTPException(404, "Chat not found.") from e
    except RuntimeError as e:
        raise HTTPException(409, str(e))

    return {"status": "started", "source_chat_id": config.source_chat_id, "mode": lf.mode}


@router.post("/stop")
async def stop_live(request: Request):
    """Stop live forwarding."""
    lf = await _get_live_forwarder(request)
    await lf.stop()
    return {"status": "stopped", "stats": lf.stats}


@router.get("/status")
async def live_status(request: Request):
    """Get live forwarder status."""
    lf = await _get_live_forwarder(request)
    return {
        "active": lf.active,
        "source_chat_id": lf.source_chat_id,
        "mode": lf.mode,
        "stats": lf.stats,
    }


@router.get("/events")
async def live_events(request: Request):
    """SSE stream of live forwarding events."""
    lf = await _get_live_forwarder(request)
    queue = lf.subscribe()

    async def event_stream():
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30.0)
                    event_type = msg["type"]
                    if event_type not in _LIVE_EVENTS:
                        logger.debug("Dropping unknown SSE event type: %s", event_type)
                        continue
                    yield f"event: {event_type}\ndata: {json.dumps(msg['data'])}\n\n"
                    if event_type == "live_stopped":
                        break
                except TimeoutError:
                    yield ": keepalive\n\n"
                    if not lf.active:
                        break
        finally:
            lf.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
