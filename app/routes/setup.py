"""Setup routes — credential provisioning for multi-user mode."""

import hashlib
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..config import get_settings
from ..crypto import derive_key, encrypt
from ..database import create_user_session, get_db
from ..middleware import (
    admit_context,
    create_session_cookie,
    extract_ip_prefix,
    hash_token,
    hash_user_agent,
    set_session_cookie,
)
from ..models import SetupCredentialsRequest
from ..rate_limiter import RateLimiter
from ..telegram_client import SessionManager
from ..user_context import (
    RegistryFullError,
    UserContext,
    remove_context,
)
from .auth import limiter

router = APIRouter(prefix="/api/setup", tags=["setup"])


@router.get("/mode")
async def get_setup_mode():
    """What a visitor has to bring: whether anyone logs in here at all, and whose API credentials are used."""
    s = get_settings()
    return {
        "single_user_mode": s.single_user_mode,
        "site_credentials": not s.single_user_mode and s.offer_site_credentials,
    }


@router.post("/credentials")
@limiter.limit("5/hour")
async def setup_credentials(request: Request, body: SetupCredentialsRequest):
    """Accept user-provided Telegram API credentials (multi-user only)."""
    if get_settings().single_user_mode:
        raise HTTPException(status_code=404, detail="Not available in single-user mode")
    return await _start_session(
        request, body.api_id, body.api_hash, stored={"api_id": body.api_id, "api_hash": body.api_hash}
    )


@router.post("/site-credentials")
@limiter.limit("5/hour")
async def use_site_credentials(request: Request):
    """Go on with the API credentials of this site, where its operator offers them."""
    s = get_settings()
    if s.single_user_mode or not s.offer_site_credentials:
        raise HTTPException(status_code=404, detail="This site does not offer its own API credentials")
    # The row only says whose credentials to use; the operator's hash stays in the settings.
    return await _start_session(request, s.telegram_api_id, s.telegram_api_hash, stored={"site": True})


async def _start_session(request: Request, api_id: int, api_hash: str, stored: dict) -> JSONResponse:
    """Create a session cookie and its row, and register a minimal UserContext.

    *stored* is what the row keeps (encrypted) to find the credentials again.
    """
    s = get_settings()

    # Create session token
    token = create_session_cookie()
    token_hash = hash_token(token)

    # Derive a per-session id from the token hash. It is the session's key id
    # (what its encryption key is derived from, for the row's whole life) and
    # stands in as user_id until account A logs in.
    # Mask to 63 bits so the value fits in a signed SQLite INTEGER column
    temp_user_id = int.from_bytes(hashlib.sha256(token.encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF

    key = derive_key(s.server_secret, temp_user_id)
    creds_blob = encrypt(
        json.dumps(stored).encode(),
        key,
    )

    # Capture session binding data
    ua_hash = hash_user_agent(request.headers.get("user-agent", ""))
    ip_pfx = extract_ip_prefix(request.client.host if request.client else "")

    # Take a registry slot first (unloading an idle session if needed), so a
    # refused request leaves nothing behind in the database.
    sm = SessionManager(api_id=api_id, api_hash=api_hash)
    ctx = UserContext(
        user_id=temp_user_id,
        key_id=temp_user_id,
        session_token=token,
        session_manager=sm,
        rate_limiter=RateLimiter(),
        api_id=api_id,
        api_hash=api_hash,
        user_agent_hash=ua_hash,
        ip_prefix=ip_pfx,
    )
    try:
        await admit_context(ctx)
    except RegistryFullError as e:
        raise HTTPException(status_code=503, detail=str(e))

    try:
        db = await get_db()
        try:
            await create_user_session(
                db,
                user_id=temp_user_id,
                session_token_hash=token_hash,
                encrypted_session_a=None,
                encrypted_session_b=None,
                encrypted_credentials=creds_blob,
                encryption_version=1,
                user_agent_hash=ua_hash,
                ip_prefix=ip_pfx,
            )
        finally:
            await db.close()
    except Exception:
        remove_context(token)
        raise

    response = JSONResponse({"status": "credentials_saved"})
    set_session_cookie(response, token)
    return response
