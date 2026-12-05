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
    SessionLimitError,
    UserContext,
    remove_context,
)
from .auth import limiter

router = APIRouter(prefix="/api/setup", tags=["setup"])


@router.get("/mode")
async def get_setup_mode():
    """Return whether the server is in single-user or multi-user mode."""
    s = get_settings()
    return {"single_user_mode": s.single_user_mode}


@router.post("/credentials")
@limiter.limit("5/hour")
async def setup_credentials(request: Request, body: SetupCredentialsRequest):
    """Accept user-provided Telegram API credentials (multi-user only).

    Creates a session cookie, encrypts credentials, stores them in the DB,
    and registers a minimal UserContext in the in-memory registry.
    """
    s = get_settings()
    if s.single_user_mode:
        raise HTTPException(status_code=404, detail="Not available in single-user mode")

    # Create session token
    token = create_session_cookie()
    token_hash = hash_token(token)

    # Derive a per-session temporary user_id from the token hash.
    # This ensures each user gets a unique encryption key even before
    # Telegram login (when the real user_id is not yet known).
    # After login, credentials are re-encrypted with the real user_id.
    # Mask to 63 bits so the value fits in a signed SQLite INTEGER column
    temp_user_id = int.from_bytes(hashlib.sha256(token.encode()).digest()[:8], "big") & 0x7FFFFFFFFFFFFFFF

    key = derive_key(s.server_secret, temp_user_id)
    creds_blob = encrypt(
        json.dumps({"api_id": body.api_id, "api_hash": body.api_hash}).encode(),
        key,
    )

    # Capture session binding data
    ua_hash = hash_user_agent(request.headers.get("user-agent", ""))
    ip_pfx = extract_ip_prefix(request.client.host if request.client else "")

    # Take a registry slot first (unloading an idle session if needed), so a
    # refused request leaves nothing behind in the database.
    sm = SessionManager(api_id=body.api_id, api_hash=body.api_hash)
    ctx = UserContext(
        user_id=temp_user_id,
        session_token=token,
        session_manager=sm,
        rate_limiter=RateLimiter(),
        api_id=body.api_id,
        api_hash=body.api_hash,
        user_agent_hash=ua_hash,
        ip_prefix=ip_pfx,
    )
    try:
        await admit_context(ctx)
    except (RegistryFullError, SessionLimitError) as e:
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
