# Telegram Message Migrator

Tool for migrating messages between two Telegram accounts. Hosted at <https://tgmigrate.com>. Backend: FastAPI + Telethon. Frontend: React SPA (Vite + DaisyUI/Tailwind).

## Architecture

- **Backend**: FastAPI, Telethon (MTProto) — single process on port 8000
- **Frontend**: React 19 SPA (Vite, TypeScript, DaisyUI/Tailwind, Zustand, React Query) — dev on port 5173, production built to `app/static/dist/`
- **Database**: SQLite (aiosqlite) for checkpoints, transfer job history, and multi-user session storage
- **Communication**: REST for CRUD, SSE for real-time transfer progress

## Commands

```bash
make install          # Install dependencies
make run              # Start on port 8000
make dev-install      # Install with dev tools (pytest, ruff)
make dev              # Show full-stack dev instructions
make build            # Build frontend + show next steps
make test             # Run tests
make lint             # Run linter
make format           # Format code
make lock             # Re-resolve uv.lock after changing dependencies (needs uv)

# Frontend:
make frontend-install # Install frontend dependencies
make frontend-dev     # Start Vite dev server on port 5173
make frontend-build   # Build frontend to app/static/dist/
make frontend-test    # Run frontend tests
make frontend-lint    # Lint frontend code (ESLint; warnings fail)

# Or directly:
pip install -e .
uvicorn app.main:app --reload --port 8000

# Docker:
docker compose up --build

# Production (Caddy auto-HTTPS):
DOMAIN=yourdomain.com docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

## Deployment

Production runs on GCP e2-micro (`us-west1-b`) behind Cloudflare proxy:

- DNS: Cloudflare, `tgmigrate.com` → VM external IP, proxied (orange cloud)
- Origin: Caddy 2.x with Let's Encrypt TLS, trusting Cloudflare's published edge ranges
- App: single uvicorn worker, multi-user mode, SQLite for sessions/credentials at rest (encrypted)
- Updates: `docker compose pull && docker compose up -d` on the VM (manual; CI publishes to GHCR)

See `scripts/gcp-bootstrap.md` for first-time provisioning.

## Project Structure

```
telegram-message-migrator/
├── app/                         # Python package
│   ├── __init__.py
│   ├── main.py                  # FastAPI entrypoint + lifespan
│   ├── cli.py                   # `telegram-migrator` console script
│   ├── config.py                # Pydantic BaseSettings (.env)
│   ├── models.py                # Pydantic request/response schemas
│   ├── database.py              # SQLite via aiosqlite
│   ├── crypto.py                # AES-256-GCM + HKDF key derivation
│   ├── user_context.py          # Per-user state registry (session_token → UserContext)
│   ├── middleware.py            # Session cookie middleware + require_user dependency
│   ├── telegram_client.py       # Dual-account Telethon SessionManager
│   ├── transfer_engine.py       # Transfer state machine + strategies
│   ├── transfer_queue.py        # Several chats, one after another, through the engine
│   ├── entities.py              # Looking up chats by id
│   ├── message_copy.py          # Copy-mode message construction
│   ├── live_forwarder.py        # Real-time message forwarding via Telethon events
│   ├── event_broadcaster.py     # SSE fan-out helper
│   ├── rate_limiter.py          # Token bucket + FloodWait backoff
│   ├── error_strategies.py      # Telegram error classification → retry/fail
│   ├── routes/
│   │   ├── auth.py              # Login/logout (JSON API)
│   │   ├── chats.py             # List dialogs, fetch messages (REST)
│   │   ├── transfer.py          # Transfer jobs (REST + SSE)
│   │   ├── live.py              # Live forwarding routes (REST + SSE)
│   │   ├── setup.py             # Credential provisioning (multi-user)
│   │   └── user.py              # User data management (multi-user)
│   └── static/                  # Frontend build output (dist/) and minimal assets
├── frontend/                    # React SPA (Vite + TypeScript)
│   ├── src/                     # React components, stores, hooks
│   ├── tests/                   # Vitest + Testing Library
│   ├── index.html               # SPA entry point
│   ├── package.json
│   ├── vite.config.ts           # Vite config (proxy /api → :8000)
│   ├── src/index.css            # Tailwind 4 entry: `@import 'tailwindcss'`, daisyUI plugin and themes
│   └── tsconfig.json
├── tests/                       # Pytest test suite (backend)
├── pyproject.toml               # Project metadata and dependencies
├── Makefile                     # Common dev tasks
├── Dockerfile                   # Multi-stage build (Node + Python)
├── docker-compose.yml           # Base compose (self-hosted)
├── docker-compose.prod.yml      # Production overlay (Caddy + resource limits)
├── caddy/
│   └── Caddyfile                # Caddy reverse proxy config (auto-HTTPS)
├── .env.example
└── LICENSE
```

## Coding Standards

- Use relative imports within the `app/` package (e.g., `from .config import settings`)
- Use Pydantic models for all request/response schemas (`app/models.py`)
- Telethon session management through `app/telegram_client.py` (injected SessionManager, no module-level singleton)
- Route modules in `app/routes/` — one file per domain (auth, chats, transfer)
- Single uvicorn worker only (Telethon `.session` files are not thread-safe)
- Lint with `ruff`, format with `ruff format`
- Python dependencies: declared in `pyproject.toml`, pinned in `uv.lock`. CI and the Docker image install from the lock file and fail if it is stale, so run `make lock` after changing a dependency
- Schema changes: append a list of statements to `_MIGRATIONS` in `app/database.py` (applied in order, tracked by `PRAGMA user_version`); never edit or reorder a migration that has shipped

### Frontend

- React 19 with TypeScript strict mode
- State: Zustand for global state, React Query for server state
- Styling: Tailwind CSS 4 + daisyUI 5. Both are configured in `src/index.css` (`@plugin "daisyui"`); there is no `tailwind.config.*`. Form fields use plain `input` / `select` (bordered by default) inside a `flex flex-col gap-1.5` wrapper; daisyUI 4's `form-control`, `label-text` and `*-bordered` classes no longer exist
- Routing: React Router v8 (declarative `BrowserRouter` API, imported from `react-router`)
- Texts: react-i18next, English and Traditional Chinese (`src/i18n/en.ts`, `zh-TW.ts`; same keys, checked by the compiler). No literal text in components. The server answers in English and `serverText()` translates it by its exact text, so a new or changed `HTTPException` detail or error reason needs an entry in `src/i18n/serverMessages.zh-TW.json` (`tests/test_server_messages.py` fails without it)
- Testing: Vitest + Testing Library
- Pages other than the landing page are loaded on demand (`src/App.tsx`); a file that is gone after a deployment reloads the page (`vite:preloadError` in `src/main.tsx`)
- Path alias: `@/*` maps to `./src/*`
- Vite dev server proxies `/api` and `/health` to FastAPI at `:8000`
- Production build outputs to `app/static/dist/`

## Key Constraints

- Telegram API credentials (`api_id`, `api_hash`) come from `.env` — never commit
- Hosted users bring their own API credentials. `OFFER_SITE_CREDENTIALS` (off by default) lets them use the operator's; such a session's row stores `{"site": true}`, never the operator's hash. The operator decides about turning it on
- Telethon `.session` files store auth state — must be in `.gitignore`
- Respect Telegram flood limits — conservative rate limiting with jitter and exponential backoff
- A QR login (`SessionManager.start_qr_login`) waits for the scan in a background task, because Telethon must be listening while the code is scanned; the page polls `/api/auth/qr/{account}/check`, and that request (or `/api/auth/status`) stores the finished login
- Two concurrent Telethon sessions (Account A + Account B) managed independently via SessionManager
- Message traversal: read history newest to oldest with `iter_messages` and keep ids, not `Message` objects (`TransferEngine._collect_plan`); copy mode re-reads objects in id ranges (`min_id` / `max_id`). Do not use `reverse=True` or fetch-by-id in the transfer loop: an earlier version recorded hangs and throttling with them, and nobody has measured since
- Job records (`transfers`, `messages`) hold ids and job settings, never message content. A hosted user's rows carry `owner_user_id` (single-user rows: NULL) and every read of them is scoped to that owner; they are deleted by "delete my data" and when the user's last session row is gone (`delete_orphaned_transfers`). Stop a job with `await engine.stop()` before deleting its rows: a job that is merely cancelled still records the message it has in hand
- No job survives a restart of the process. Startup marks unfinished jobs `interrupted` (`init_db`); the dashboard offers the caller's latest one, and Continue starts a new job with the stored settings, which skips what the records say was transferred. Nothing restarts by itself, and continuing is refused if the Telegram accounts logged in differ from the job's
- A queue (`TransferQueue`) runs one job per chat through the user's one engine. Its jobs share `transfers.batch_id` and are all recorded up front as `queued`; "a transfer is running" means engine or queue (`UserContext.is_busy`, `_refuse_while_busy`). Continue and Discard act on every interrupted job of the queue. An error in `ACCOUNT_ERRORS`, or of this server's own database, leaves the chat in hand and the remaining ones `interrupted`
- Hosted job slots (`MAX_CONCURRENT_JOBS`): a job holds a slot while it works and gives it back for waits that can last hours (pause, auto-pause, daily cap), then queues again (`TransferEngine._take_slot` / `_give_slot`). A new long wait in the engine must do the same
- Message ids are shared between accounts only in channels and supergroups; private chats and basic groups number messages per account (`app/entities.py`). Never use an id read by one account with the other account's client outside a channel, and look chats up with `resolve_chat` / `resolve_peer`: a hosted session knows no chat after a restart
- Files in Copy mode are sent by reference (`TransferEngine._files_for_destination`). Only when that is refused are they downloaded, to temp files, not memory, and uploaded; an upload over 2 GB (Telegram's non-Premium limit, `TransferEngine._UPLOAD_LIMIT`) is skipped
- Telethon gives up on a lost connection after `connection_retries` attempts and then fails every request at once. A loop that waits out a FloodWait must end when the job is cancelled: Telethon refuses requests during the wait without yielding, so it would block the server. The engine waits for the connection itself (`TransferEngine._restore_connection`); live forwarding has a task for it (`LiveForwarder._keep_connected`). A new read or send outside these must do the same. Connect a client with `connect()` in `app/telegram_client.py`: Telethon's own, when it fails half-way, leaves a client that claims to be connected and never gets an update. Disconnecting a client cancels the event handlers that are still at work, so a handler only queues what it received (`LiveForwarder._forward_incoming`)
- Target `new_chat`: the engine creates a private channel (from a channel) or supergroup (from anything else) once the plan has something to send, and records it in `transfers.dest_chat_id`; the next job on the same source and accounts reuses it (`get_created_chat`)
- An album is one unit in the transfer loop (`_Plan.units`), sent in one request, but each of its messages takes its own rate-limiter token and counts towards the cap

## Rate Limiting Strategy

- Forward: 3s base delay + 40% jitter per message
- Copy text: 3.5s + 40% jitter
- Copy file: 5s + 30% jitter
- Batch cooldown: 15s pause every 20 messages
- Long pause: 1-3 min random rest every 100 messages
- Daily cap: 1500 messages in any 24 hours. At the cap a job waits until messages of the day before leave the count and continues by itself, in stretches of about 100 (`TransferEngine._wait_for_daily_window`, `RateLimiter.seconds_until_daily_room`). The send times are in memory; when a job starts they are restored from the owner's job records of the last 24 hours (`RateLimiter.restore_daily`), so a restart does not hand out a new allowance
- Average pace with the waits above: about 4.5 s per forwarded message, 4.95 s per copied text (`average_seconds_per_message`, checked against the limiter on a simulated clock in `tests/test_rate_limiter.py`). Jitter moves each send inside its interval; it does not slow the average
- FloodWait: obey wait time, halve rate, auto-pause after 2 occurrences in 30 min

## Git Conventions

- Conventional Commits 1.0.0: `feat:`, `fix:`, `chore:`, `docs:`, etc.
- Branch naming: `<type>/<short-description>` (e.g., `feat/chat-browser`)
- Never push to `main` directly
- Squash merge PRs; delete branch after merge
