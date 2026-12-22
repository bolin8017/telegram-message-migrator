"""Session cookie middleware — glue between HTTP requests and UserContext."""

import asyncio
import hashlib
import logging
import secrets
from datetime import UTC, datetime

from fastapi import HTTPException, Request

from .user_context import (
    RegistryFullError,
    UserContext,
    get_context,
    pick_eviction_candidate,
    register_context,
    remove_context,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Token helpers
# ---------------------------------------------------------------------------


def create_session_cookie() -> str:
    """Generate a cryptographically secure session token (URL-safe, 32 bytes)."""
    return secrets.token_urlsafe(32)


def _sha256_hex(value: str) -> str:
    """SHA-256 hex digest of a string value."""
    return hashlib.sha256(value.encode()).hexdigest()


hash_token = _sha256_hex
"""SHA-256 hash a raw token for safe DB storage (never store raw tokens)."""

hash_user_agent = _sha256_hex
"""SHA-256 hash of User-Agent string for session binding."""


def extract_ip_prefix(ip: str) -> str:
    """Extract network prefix from an IP address (first 3 octets IPv4, first 4 groups IPv6)."""
    if ":" in ip:
        return ":".join(ip.split(":")[:4])
    return ".".join(ip.split(".")[:3])


# ---------------------------------------------------------------------------
# Caller resolution — the one place that answers "who is calling?"
# ---------------------------------------------------------------------------

# token -> lock, so that concurrent requests arriving right after a restart
# rebuild a context once instead of once per request.
_rebuild_locks: dict[str, asyncio.Lock] = {}


async def get_user_context(request: Request) -> UserContext:
    """Resolve the caller's :class:`UserContext` in either operating mode.

    Single-user mode has one implicit user whose objects live on
    ``app.state``. Multi-user mode resolves the ``session_id`` cookie,
    rebuilding the context from the database when it is not in memory
    (after a restart), then applies the session binding and records
    activity.

    Raises:
        HTTPException(401): No cookie, unknown or expired session, or the
            session binding no longer matches (multi-user mode only).
    """
    from .config import get_settings

    if get_settings().single_user_mode:
        state = request.app.state
        return UserContext(
            user_id=0,
            session_token="",
            session_manager=state.session_manager,
            engine=getattr(state, "engine", None),
            queue=getattr(state, "transfer_queue", None),
            live_forwarder=getattr(state, "live_forwarder", None),
        )
    return await require_user(request)


async def resolve_session_manager(request: Request):
    """Return the caller's SessionManager.

    Raises:
        HTTPException(401): See :func:`get_user_context`.
        HTTPException(400): The session exists but has no SessionManager yet.
    """
    ctx = await get_user_context(request)
    if ctx.session_manager is None:
        raise HTTPException(400, "Session incomplete. Please complete login.")
    return ctx.session_manager


async def require_multi_user(request: Request) -> UserContext:
    """FastAPI dependency — require multi-user mode and a valid session.

    Raises:
        HTTPException(404): If running in single-user mode.
        HTTPException(401): If no valid session (delegated to ``require_user``).
    """
    from .config import get_settings

    if get_settings().single_user_mode:
        raise HTTPException(404, "Not available in single-user mode")
    return await require_user(request)


async def require_user(request: Request) -> UserContext:
    """Resolve the current multi-user session from the ``session_id`` cookie.

    Raises:
        HTTPException(401): If no cookie, the session cannot be found or
            rebuilt, or the session binding does not match.
    """
    token = request.cookies.get("session_id")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    ctx = get_context(token)
    if ctx is None:
        # Not in memory: the server may have restarted — rebuild from the DB.
        ctx = await _get_or_rebuild(token, request)
        if ctx is None:
            raise HTTPException(status_code=401, detail="Session expired")

    check_session_binding(ctx, request)
    ctx.last_active = datetime.now(UTC)
    return ctx


async def _get_or_rebuild(token: str, request: Request) -> UserContext | None:
    lock = _rebuild_locks.setdefault(token, asyncio.Lock())
    try:
        async with lock:
            return get_context(token) or await _rebuild_user_context(token, request)
    finally:
        if not lock.locked():
            _rebuild_locks.pop(token, None)


def set_session_cookie(response, token: str) -> None:
    """Set (or renew) the session cookie; its lifetime restarts on each call."""
    from .config import get_settings

    s = get_settings()
    response.set_cookie(
        "session_id",
        token,
        httponly=True,
        samesite="strict",
        secure=not s.single_user_mode,
        max_age=s.session_expiry_days * 86400,
    )


async def admit_context(ctx: UserContext) -> None:
    """Register *ctx*, unloading the idlest session if the registry is full.

    The unloaded session keeps its database row, so its next request
    rebuilds it. Sessions doing work are never unloaded.

    Raises:
        RegistryFullError: Every session in memory is busy.
    """
    from .config import get_settings

    s = get_settings()
    limits = {"max_contexts": s.max_user_contexts}
    try:
        register_context(ctx, **limits)
        return
    except RegistryFullError:
        victim = pick_eviction_candidate()
        if victim is None:
            raise
    # No await between removing the victim and registering the newcomer, so
    # no other request can take the freed slot.
    remove_context(victim.session_token)
    register_context(ctx, **limits)
    logger.info("Registry full: unloaded idle session of user %d", victim.user_id)
    await shutdown_context(victim)


async def shutdown_context(ctx: UserContext) -> None:
    """Stop a context's work and disconnect its Telegram clients (best effort)."""
    try:
        if getattr(ctx.queue, "is_running", False) is True:
            await ctx.queue.stop()
        if getattr(ctx.engine, "is_running", False) is True:
            await ctx.engine.stop()  # its last record is written before anyone deletes the user's rows
        if getattr(ctx.live_forwarder, "active", False) is True:
            await ctx.live_forwarder.stop()
    except Exception:
        logger.warning("Failed to stop work for user %d", ctx.user_id, exc_info=True)
    if ctx.session_manager is not None:
        try:
            await ctx.session_manager.disconnect_all()
        except Exception:
            logger.warning("Failed to disconnect clients for user %d", ctx.user_id, exc_info=True)


def attach_runtime(ctx: UserContext, app) -> None:
    """Give a context its TransferEngine, TransferQueue and LiveForwarder if it lacks them.

    Used after login and after a rebuild, so both paths produce a context
    that can run transfers.
    """
    from .config import get_settings
    from .live_forwarder import LiveForwarder
    from .rate_limiter import RateLimiter
    from .transfer_engine import TransferEngine
    from .transfer_queue import TransferQueue

    s = get_settings()
    if ctx.engine is None:
        ctx.engine = TransferEngine(
            session_manager=ctx.session_manager,
            semaphore=getattr(app.state, "semaphore", None),
            max_messages=s.max_messages_per_job,
        )
    if ctx.queue is None:
        ctx.queue = TransferQueue(ctx.engine, ctx.session_manager)
    if ctx.live_forwarder is None:
        ctx.live_forwarder = LiveForwarder(session_manager=ctx.session_manager)
    if ctx.rate_limiter is None:
        ctx.rate_limiter = RateLimiter()


# ---------------------------------------------------------------------------
# Session binding validation
# ---------------------------------------------------------------------------


def validate_session_binding(stored_ua: str, current_ua: str) -> bool:
    """Check whether a session's UA binding is still acceptable.

    Policy (OWASP Session Management):
    - UA changed -> False (UA should never change within a session)
    - UA same    -> True
    """
    return stored_ua == current_ua


def check_session_binding(ctx: UserContext, request: Request) -> None:
    """Validate session binding for a UserContext; raise 401 on mismatch."""
    if not ctx.user_agent_hash:
        return
    current_ua = hash_user_agent(request.headers.get("user-agent", ""))
    if not validate_session_binding(ctx.user_agent_hash, current_ua):
        logger.warning("Session binding mismatch for user %d", ctx.user_id)
        raise HTTPException(status_code=401, detail="Session binding changed. Please re-login.")


# ---------------------------------------------------------------------------
# Context rebuild (after server restart)
# ---------------------------------------------------------------------------


async def _rebuild_user_context(token: str, request: Request) -> UserContext | None:
    """Attempt to rebuild a UserContext from a persisted DB session.

    Steps:
    1. Hash token -> look up ``user_sessions`` row in DB.
    2. Check the session binding before touching Telegram.
    3. Derive encryption key from ``server_secret`` + the row's ``key_id``.
    4. Decrypt StringSession blobs and credentials.
    5. Reconnect Telethon client and verify ``is_user_authorized()``.
    6. Attach engine and live forwarder, register in the in-memory registry.

    Returns ``None`` on any failure (defensive).
    """
    sm = None
    try:
        from .config import get_settings
        from .crypto import CryptoError, decrypt, derive_key
        from .database import get_db, get_user_session

        token_hash = hash_token(token)
        db = await get_db()
        try:
            row = await get_user_session(db, token_hash)
        finally:
            await db.close()

        if row is None:
            return None

        stored_ua = row["user_agent_hash"]
        if stored_ua and not validate_session_binding(
            stored_ua, hash_user_agent(request.headers.get("user-agent", ""))
        ):
            logger.warning("Session binding mismatch while rebuilding user %d", row["user_id"])
            return None

        user_id: int = row["user_id"]
        settings = get_settings()

        if not settings.server_secret:
            logger.error("Cannot rebuild session: server_secret not configured")
            return None

        key_id: int = row["key_id"]
        key = derive_key(settings.server_secret, key_id, version=row["encryption_version"])

        # Decrypt credentials (api_id, api_hash)
        api_id = 0
        api_hash = ""
        if row["encrypted_credentials"]:
            try:
                import json

                creds_json = decrypt(row["encrypted_credentials"], key)
                creds = json.loads(creds_json)
                if creds.get("site"):
                    creds = {"api_id": settings.telegram_api_id, "api_hash": settings.telegram_api_hash}
                api_id = creds.get("api_id", 0)
                api_hash = creds.get("api_hash", "")
            except (CryptoError, json.JSONDecodeError) as exc:
                logger.warning("Failed to decrypt credentials for user %d: %s", user_id, exc)
                return None

        # Decrypt StringSession blobs
        _session_a_str: str | None = None
        _session_b_str: str | None = None
        if row["encrypted_session_a"]:
            try:
                _session_a_str = decrypt(row["encrypted_session_a"], key).decode()
            except CryptoError as exc:
                logger.warning("Failed to decrypt session_a for user %d: %s", user_id, exc)
                return None

        if row["encrypted_session_b"]:
            try:
                _session_b_str = decrypt(row["encrypted_session_b"], key).decode()
            except CryptoError as exc:
                logger.warning("Failed to decrypt session_b for user %d: %s", user_id, exc)
                return None

        # Reconnect Telethon clients using StringSession and verify auth
        if not api_id or not api_hash:
            logger.warning("Cannot rebuild session for user %d: missing credentials", user_id)
            return None

        from .rate_limiter import RateLimiter
        from .telegram_client import SessionManager

        sm = SessionManager(api_id=api_id, api_hash=api_hash)
        has_login = False

        # Reconnect each account that has a saved session blob
        for account, session_str in [("account_a", _session_a_str), ("account_b", _session_b_str)]:
            if session_str is None:
                continue
            try:
                client = sm.get_client(account, session_string=session_str)
                await client.connect()
                has_login = True
                if not await client.is_user_authorized():
                    logger.warning(
                        "Session for user %d account %s is no longer authorized",
                        user_id,
                        account,
                    )
                    # Session invalid — delete DB records and bail
                    db = await get_db()
                    try:
                        from .database import delete_user_session

                        await delete_user_session(db, token_hash)
                    finally:
                        await db.close()
                    # Clean up any already-connected clients
                    try:
                        await sm.disconnect_all()
                    except Exception:
                        logger.debug("Cleanup disconnect failed for user %d", user_id, exc_info=True)
                    return None
            except Exception:
                logger.exception("Failed to reconnect account %s for user %d", account, user_id)
                # Clean up any already-connected clients
                try:
                    await sm.disconnect_all()
                except Exception:
                    logger.debug("Cleanup disconnect failed for user %d", user_id, exc_info=True)
                return None

        ctx = UserContext(
            user_id=user_id,
            key_id=key_id,
            session_token=token,
            session_manager=sm,
            rate_limiter=RateLimiter(),
            api_id=api_id,
            api_hash=api_hash,
            user_agent_hash=row["user_agent_hash"],
            ip_prefix=row["ip_prefix"],
        )
        if has_login:
            attach_runtime(ctx, request.app)
        try:
            await admit_context(ctx)
        except RegistryFullError:
            await shutdown_context(ctx)
            raise HTTPException(status_code=503, detail="Server is at capacity. Please try again later.") from None
        logger.info("Rebuilt user context for user %d from DB", user_id)
        return ctx

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unexpected error rebuilding user context")
        remove_context(token)
        if sm is not None:
            try:
                await sm.disconnect_all()
            except Exception:
                logger.debug("Cleanup disconnect failed after rebuild error", exc_info=True)
        return None
