import asyncio
import logging
import logging.handlers
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from .config import get_settings, init_settings, validate_settings_for_mode
from .database import init_db
from .routes import auth, chats, live, transfer
from .routes import setup as setup_routes
from .routes import user as user_routes


class _JsonFormatter(logging.Formatter):
    """Minimal JSON log formatter (one-line JSON per record)."""

    def format(self, record: logging.LogRecord) -> str:
        import json

        payload: dict[str, object] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _setup_logging() -> None:
    """Configure logging. Text or JSON output via LOG_FORMAT env."""
    s = get_settings()
    formatter: logging.Formatter
    if s.log_format.lower() == "json":
        formatter = _JsonFormatter()
    else:
        formatter = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s  %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if s.log_file:
        s.log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(s.log_file, maxBytes=10_000_000, backupCount=3))
    for h in handlers:
        h.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers.clear()
    for h in handlers:
        root.addHandler(h)
    root.setLevel(s.log_level.upper())
    # Quiet noisy libraries
    logging.getLogger("telethon").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)


# A session that never completed a Telegram login is dropped after this long
# without a request. It holds only the credentials the visitor typed in.
_UNFINISHED_SESSION_TTL = timedelta(hours=1)


async def cleanup_sessions(settings) -> None:
    """One cleanup pass over multi-user sessions.

    A session ends ``session_expiry_days`` after its last request (one hour
    if it never logged in). Activity is tracked in memory on every request
    and written to the database here, so the database row is the single
    record of whether a session is still alive.
    """
    from .database import (
        cleanup_expired_sessions,
        cleanup_message_date_cache,
        cleanup_unfinished_sessions,
        delete_orphaned_transfers,
        get_db,
        get_session_token_hashes,
        update_session_last_active,
    )
    from .middleware import hash_token, shutdown_context
    from .user_context import get_all_contexts, remove_context

    log = logging.getLogger(__name__)
    db = await get_db()
    try:
        for token, ctx in get_all_contexts().items():
            if ctx.last_active != ctx.last_active_persisted:
                await update_session_last_active(db, hash_token(token), ctx.last_active)
                ctx.last_active_persisted = ctx.last_active

        deleted = await cleanup_expired_sessions(db, settings.session_expiry_days)
        deleted += await cleanup_unfinished_sessions(db, _UNFINISHED_SESSION_TTL)
        if deleted:
            log.info("Cleaned up %d expired sessions", deleted)
        alive = await get_session_token_hashes(db)
        # Cached message dates may not outlive the sessions that produced them.
        await cleanup_message_date_cache(db, timedelta(days=settings.session_expiry_days))
    finally:
        await db.close()

    # Unload contexts whose session row is gone.
    for token, ctx in get_all_contexts().items():
        if hash_token(token) not in alive:
            remove_context(token)
            await shutdown_context(ctx)

    # Job records do not outlive their user's sessions. This runs after the
    # contexts above have stopped, so no job is still writing them.
    db = await get_db()
    try:
        orphaned = await delete_orphaned_transfers(db)
        if orphaned:
            log.info("Removed the records of %d transfer jobs whose user has no session left", orphaned)
    finally:
        await db.close()


async def _cleanup_loop(settings) -> None:
    """Background task: expire inactive multi-user sessions."""
    while True:
        try:
            await asyncio.sleep(60)  # run every 60 seconds
            await cleanup_sessions(settings)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger(__name__).exception("Cleanup loop error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    init_settings()
    s = get_settings()
    validate_settings_for_mode(s)  # fail fast on bad config
    _setup_logging()
    await init_db()

    if s.single_user_mode:
        # SINGLE_USER_MODE: preserve current behavior exactly
        from .live_forwarder import LiveForwarder
        from .telegram_client import SessionManager
        from .transfer_engine import TransferEngine
        from .transfer_queue import TransferQueue

        sm = SessionManager(
            api_id=s.telegram_api_id,
            api_hash=s.telegram_api_hash,
            session_dir=s.session_dir,
        )
        await sm.connect_all()
        app.state.session_manager = sm
        app.state.engine = TransferEngine(session_manager=sm)
        app.state.transfer_queue = TransferQueue(app.state.engine, sm)
        app.state.live_forwarder = LiveForwarder(session_manager=sm)
    else:
        # Multi-user mode: initialize semaphore and cleanup task
        app.state.semaphore = asyncio.Semaphore(s.max_concurrent_jobs)
        app.state.cleanup_task = asyncio.create_task(_cleanup_loop(s))

    logging.getLogger(__name__).info(
        "Application started (mode=%s)",
        "single-user" if s.single_user_mode else "multi-user",
    )
    yield

    # Shutdown
    if s.single_user_mode:
        # Before the connections go: a job would take their loss for failed messages.
        await app.state.transfer_queue.interrupt()
        await app.state.engine.interrupt()
        await app.state.session_manager.disconnect_all()
    else:
        app.state.cleanup_task.cancel()
        try:
            await app.state.cleanup_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Telegram Message Migrator", lifespan=lifespan)


def _parse_cors_origins(env_value: str | None) -> list[str]:
    if env_value is None:
        return ["http://localhost:5173", "http://localhost:8000"]
    return [o.strip() for o in env_value.split(",") if o.strip()]


_allowed_origins = _parse_cors_origins(get_settings().cors_origins)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)

# Rate limiting
app.state.limiter = auth.limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Static files
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

# Routers
app.include_router(auth.router)
app.include_router(chats.router)
app.include_router(transfer.router)
app.include_router(live.router)
app.include_router(setup_routes.router)
app.include_router(user_routes.router)


@app.get("/health")
async def health():
    """Health check endpoint for Docker / monitoring."""
    return {"status": "ok"}


# SPA static files (production build)
dist_dir = Path(__file__).parent / "static" / "dist"
if dist_dir.exists():
    # Serve built assets (JS, CSS, images) from dist/assets/
    app.mount("/assets", StaticFiles(directory=dist_dir / "assets"), name="spa-assets")

    # Catch-all: serve index.html for any unmatched GET route (SPA client-side routing)
    @app.get("/{full_path:path}", response_class=HTMLResponse)
    async def spa_fallback(request: Request, full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail=f"API endpoint not found: /{full_path}")
        return FileResponse(dist_dir / "index.html")
else:
    # Development fallback when frontend isn't built
    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return HTMLResponse(
            "<html><body>"
            "<h1>Telegram Message Migrator</h1>"
            "<p>API is running. Build the frontend with: cd frontend &amp;&amp; npm run build</p>"
            "</body></html>"
        )
