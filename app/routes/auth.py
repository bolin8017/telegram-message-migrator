"""Auth routes — JSON API for Telegram login flow.

Every step runs against the caller's own SessionManager, resolved through
``get_user_context`` in both operating modes.
"""

import logging

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from telethon import errors

from ..config import get_settings
from ..middleware import get_user_context, set_session_cookie
from ..models import (
    AccountInfo,
    AuthStatusResponse,
    SendCodeRequest,
    Submit2FARequest,
    SubmitCodeRequest,
)
from ..telegram_client import AccountKey, SessionManager
from ..user_context import UserContext

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

limiter = Limiter(key_func=get_remote_address)


# ── Helpers: resolve the caller ───────────────────────────────────────


async def _optional_context(request: Request) -> UserContext | None:
    """The caller's context, or None when there is no valid session."""
    try:
        return await get_user_context(request)
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        return None


async def _optional_session_manager(request: Request) -> SessionManager | None:
    """The caller's SessionManager, or None when there is no valid session."""
    ctx = await _optional_context(request)
    return ctx.session_manager if ctx else None


# ── Persisting a completed login (multi-user) ─────────────────────────


async def _persist_login(request: Request, ctx: UserContext, account: AccountKey) -> None:
    """Store a freshly logged-in account in the caller's session row.

    1. Encrypt the account's StringSession with the session's own key (derived
       from ``key_id``, fixed at setup) and store it in the session row.
    2. For account A, record its Telegram id as the row's ``user_id`` and apply
       the per-user session limit.
    3. Give the context its engine and live forwarder.
    """
    from ..crypto import derive_key, encrypt
    from ..database import get_db, set_session_user_id, update_session_data
    from ..middleware import attach_runtime, hash_token

    s = get_settings()
    sm = ctx.session_manager
    token_hash = hash_token(ctx.session_token)

    session_str = sm.get_session_string(account)
    encrypted_session = None
    if session_str:
        encrypted_session = encrypt(session_str.encode(), derive_key(s.server_secret, ctx.key_id))

    db = await get_db()
    try:
        await update_session_data(db, token_hash, **{f"encrypted_session_{account[-1]}": encrypted_session})
        if account == "account_a":
            account_id = await sm.get_account_id(account)
            await _end_surplus_sessions(db, account_id, keep=s.max_sessions_per_user - 1, current=token_hash)
            await set_session_user_id(db, token_hash, account_id)
            ctx.user_id = account_id
    finally:
        await db.close()

    attach_runtime(ctx, request.app)
    logger.info("Login stored for user %d (account %s)", ctx.user_id, account)


async def _end_surplus_sessions(db, user_id: int, keep: int, current: str) -> None:
    """Keep the *keep* most recently active other sessions of a Telegram user; end the rest.

    Called just before the session *current* is bound to *user_id*, so the
    newest login always succeeds and the least recently used session gives way.
    """
    from ..database import delete_user_session, get_user_session_by_user_id
    from ..middleware import hash_token, shutdown_context
    from ..user_context import get_all_contexts, remove_context

    others = [row for row in await get_user_session_by_user_id(db, user_id) if row["session_token_hash"] != current]
    surplus = others[max(keep, 0) :]
    if not surplus:
        return
    ended = {row["session_token_hash"] for row in surplus}
    for token_hash in ended:
        await delete_user_session(db, token_hash)
    for token, other in get_all_contexts().items():
        if hash_token(token) in ended:
            remove_context(token)
            await shutdown_context(other)
    logger.info("Ended %d older session(s) of user %d (per-user limit)", len(ended), user_id)


# ── Routes ────────────────────────────────────────────────────────────


@router.get("/status", response_model=AuthStatusResponse)
async def get_auth_status(request: Request, response: Response):
    """Return authorization status for both accounts."""
    result: dict = {"account_a": None, "account_b": None}

    # Report "not logged in" (not 401) when there is no valid session — the
    # onboarding wizard calls this endpoint to find out where the user stands.
    ctx = await _optional_context(request)
    sm = ctx.session_manager if ctx else None
    if ctx and ctx.session_token:
        # Every page load passes through here: restart the cookie's lifetime so
        # it ends SESSION_EXPIRY_DAYS after the last visit, like the DB row.
        set_session_cookie(response, ctx.session_token)

    if sm is not None:
        for account in ("account_a", "account_b"):
            try:
                if (login := sm.qr_login(account)) and login.state == "done":
                    # Scanned, and the page was closed or reloaded before it asked.
                    await _finalize_login(request, ctx, sm, account)
                info = await sm.get_user_info(account)
                if info:
                    result[account] = AccountInfo(**info)
            except Exception:
                # Connection or auth check failed — treat as not logged in
                logger.warning("Failed to check auth for %s", account, exc_info=True)

    return AuthStatusResponse(**result, has_credentials=sm is not None)


async def _login_session_manager(request: Request) -> tuple[UserContext, SessionManager]:
    """The caller's context and SessionManager for a login step.

    In multi-user mode this requires the session created by the credentials
    step, so the Telegram client is built from the caller's own API
    credentials and a login can never be started anonymously.
    """
    ctx = await get_user_context(request)
    if ctx.session_manager is None:
        raise HTTPException(status_code=400, detail="Session incomplete. Please enter your API credentials first.")
    return ctx, ctx.session_manager


def _require_pending_login(sm: SessionManager, account: AccountKey):
    pending = sm.pending_login(account)
    if pending is None:
        raise HTTPException(status_code=400, detail="No login in progress. Please request a code first.")
    if pending.expired:
        sm.finish_login(account)
        raise HTTPException(status_code=400, detail="Login expired. Please request a new code.")
    return pending


def _flood_wait_response(exc: errors.FloodWaitError) -> JSONResponse:
    return JSONResponse({"detail": "Rate limited", "wait_seconds": exc.seconds}, status_code=429)


async def _begin_login(request: Request, account: AccountKey, begin):
    """Run *begin* (which asks Telegram for a login) and explain a refusal.

    Returns its result, or the response to send instead.
    """
    _ctx, sm = await _login_session_manager(request)
    try:
        if await sm.is_authorized(account):
            raise HTTPException(status_code=409, detail="This account is already logged in. Log out first.")
        return await begin(sm)
    except errors.PhoneNumberInvalidError:
        raise HTTPException(status_code=422, detail="Invalid phone number")
    except (errors.ApiIdInvalidError, errors.ApiIdPublishedFloodError):
        raise HTTPException(
            status_code=422,
            detail="Telegram rejected the API credentials. Check your api_id and api_hash.",
        )
    except errors.FloodWaitError as e:
        return _flood_wait_response(e)
    except (TimeoutError, OSError) as e:
        logger.warning("Failed to connect to Telegram for %s: %s", account, e)
        raise HTTPException(status_code=502, detail="Cannot connect to Telegram. Please try again.")
    except errors.RPCError as e:
        logger.warning("Telegram refused to begin a login for %s: %s", account, e)
        raise HTTPException(status_code=502, detail="Telegram did not start the login. Please try again.")


@router.post("/send-code/{account}")
@limiter.limit("3/10minutes")
async def send_code(request: Request, account: AccountKey, body: SendCodeRequest):
    """Send a verification code to the given phone number.

    The phone_code_hash stays server-side, on the caller's SessionManager.
    Calling this again for the same slot (resend, or a different number)
    replaces the login in progress.
    """
    phone = body.phone.strip()
    if not phone:
        raise HTTPException(status_code=422, detail="Phone number is required")

    async def request_code(sm: SessionManager) -> dict:
        sent = await sm.get_client(account).send_code_request(phone)
        sm.start_login(account, phone, sent.phone_code_hash)
        return {"status": "code_sent"}

    return await _begin_login(request, account, request_code)


async def _finalize_login(request: Request, ctx: UserContext, sm: SessionManager, account: AccountKey) -> dict:
    """Shared post-login logic for submit_code and submit_2fa."""
    sm.finish_login(account)

    info = None
    try:
        info = await sm.get_user_info(account)
    except (TimeoutError, OSError, errors.RPCError):
        logger.warning("Failed to get user info for %s after login", account, exc_info=True)

    if not get_settings().single_user_mode:
        try:
            await _persist_login(request, ctx, account)
        except Exception:
            # A login that is not in the session row would vanish at the next
            # restart and has no transfer engine. Undo it, so the user is either
            # logged in for good or can simply try again.
            logger.exception("Failed to store login in the session; logging %s out again", account)
            try:
                await sm.logout(account)
            except (TimeoutError, OSError, errors.RPCError):
                logger.warning("Could not log %s out after a failed login", account, exc_info=True)
            raise HTTPException(status_code=500, detail="The login could not be saved. Please try again.")
    return {"status": "success", "user": AccountInfo(**info).model_dump() if info else None}


async def _refuse_unless_logged_in(sm: SessionManager, account: AccountKey, exc: Exception) -> None:
    """Explain why signing in failed. Returns if Telegram had accepted the login before the error."""
    logger.warning("Sign-in of %s ended with an error: %s", account, exc)
    if await sm.login_went_through(account):
        return
    if isinstance(exc, OSError):
        raise HTTPException(status_code=502, detail="Cannot connect to Telegram. Please try again.")
    raise HTTPException(status_code=502, detail="Telegram rejected the login. Please request a new code.")


@router.post("/submit-code/{account}")
@limiter.limit("5/5minutes")
async def submit_code(request: Request, account: AccountKey, body: SubmitCodeRequest):
    """Submit the verification code to complete sign-in."""
    code = body.code.strip()
    if not code:
        raise HTTPException(status_code=422, detail="Verification code is required")

    ctx, sm = await _login_session_manager(request)
    pending = _require_pending_login(sm, account)

    try:
        await sm.get_client(account).sign_in(pending.phone, code, phone_code_hash=pending.phone_code_hash)
    except errors.SessionPasswordNeededError:
        return {"status": "2fa_required"}
    except errors.PhoneCodeInvalidError:
        raise HTTPException(status_code=422, detail="Invalid verification code")
    except errors.PhoneCodeExpiredError:
        sm.finish_login(account)
        raise HTTPException(status_code=422, detail="Code expired. Please request a new one.")
    except errors.FloodWaitError as e:
        return _flood_wait_response(e)
    except (errors.RPCError, OSError) as e:
        await _refuse_unless_logged_in(sm, account, e)

    return await _finalize_login(request, ctx, sm, account)


@router.post("/submit-2fa/{account}")
@limiter.limit("3/10minutes")
async def submit_2fa(request: Request, account: AccountKey, body: Submit2FARequest):
    """Submit the 2FA password to complete sign-in."""
    password = body.password.strip()
    if not password:
        raise HTTPException(status_code=422, detail="2FA password is required")

    ctx, sm = await _login_session_manager(request)
    _require_pending_login(sm, account)

    try:
        await sm.get_client(account).sign_in(password=password)
    except errors.PasswordHashInvalidError:
        raise HTTPException(status_code=422, detail="Incorrect 2FA password")
    except errors.FloodWaitError as e:
        return _flood_wait_response(e)
    except (errors.RPCError, OSError) as e:
        await _refuse_unless_logged_in(sm, account, e)

    return await _finalize_login(request, ctx, sm, account)


@router.post("/qr/{account}")
@limiter.limit("10/10minutes")
async def start_qr_login(request: Request, account: AccountKey):
    """Offer a QR code that logs the account in when its Telegram app scans it."""

    async def offer_code(sm: SessionManager) -> dict:
        return {"status": "waiting", "url": (await sm.start_qr_login(account)).url}

    return await _begin_login(request, account, offer_code)


@router.post("/qr/{account}/check")
@limiter.limit("120/minute")
async def check_qr_login(request: Request, account: AccountKey):
    """Where a QR login stands. Answers with the current code while it waits, and completes the login once scanned."""
    ctx, sm = await _login_session_manager(request)
    login = sm.qr_login(account)
    if login is None:
        raise HTTPException(status_code=400, detail="No login in progress. Please start again.")
    if login.state == "done":
        return await _finalize_login(request, ctx, sm, account)
    if login.state == "password":
        return {"status": "2fa_required"}
    if login.state == "waiting":
        return {"status": "waiting", "url": login.url}
    sm.finish_login(account)
    if login.state == "expired":
        raise HTTPException(status_code=400, detail="The QR code was not scanned in time. Please try again.")
    # Not a 502: the page takes those for a passing problem of the connection and asks again.
    raise HTTPException(status_code=400, detail="The login with the QR code did not work. Please try again.")


@router.post("/logout/{account}")
async def logout(request: Request, account: AccountKey):
    """Log the account out of Telegram and forget what was stored for it."""
    from ..database import clear_session_account, delete_cached_message_dates, get_db
    from ..middleware import hash_token

    ctx = await _optional_context(request)
    sm = ctx.session_manager if ctx else None
    if sm is not None and await sm.is_authorized(account):
        account_id = await sm.get_account_id(account)
        await sm.logout(account)
        db = await get_db()
        try:
            if account_id is not None:
                await delete_cached_message_dates(db, [str(account_id)])
            if ctx.session_token:
                # Multi-user: drop the stored session too, or the next rebuild
                # would find a dead session and discard the whole browser session.
                await clear_session_account(db, hash_token(ctx.session_token), account)
        finally:
            await db.close()
    return {"status": "ok"}
