"""A session's encryption key does not change when accounts log in.

The key is derived from a ``key_id`` fixed when the session row is created.
Logging in the second account must not leave the first account's session
blob encrypted under a different key than the row can derive. The Telegram
id of account A is stored separately and drives the per-user session limit.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.middleware import hash_token
from app.routes import auth, transfer
from app.routes import setup as setup_routes
from app.routes.auth import limiter
from app.telegram_client import SessionManager

from .conftest import TEST_API_HASH, TEST_API_ID, TEST_SERVER_SECRET

ACCOUNT_A_ID = 111
ACCOUNT_B_ID = 222


@pytest.fixture(autouse=True)
def clean_auth_state():
    limiter._storage.reset()
    limiter.enabled = False
    yield
    limiter.enabled = True
    limiter._storage.reset()


@pytest.fixture
async def multi_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    application = FastAPI()
    for router in (auth, transfer, setup_routes):
        application.include_router(router.router)
    application.state.semaphore = asyncio.Semaphore(2)

    from app.database import init_db

    await init_db()
    application.state.db_path = str(tmp_path / "test.db")
    return application


def _telegram_client(user_id: int, session_string: str, *, authorized: bool) -> MagicMock:
    client = MagicMock()
    client.is_connected = MagicMock(return_value=True)
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    sent = MagicMock()
    sent.phone_code_hash = "hash"
    client.send_code_request = AsyncMock(return_value=sent)
    state = {"authorized": authorized}

    async def sign_in(*args, **kwargs):
        state["authorized"] = True

    async def log_out():
        state["authorized"] = False

    client.sign_in = AsyncMock(side_effect=sign_in)
    client.log_out = AsyncMock(side_effect=log_out)
    client.is_user_authorized = AsyncMock(side_effect=lambda: state["authorized"])
    me = MagicMock()
    me.id = user_id
    me.user_id = user_id  # what get_me(input_peer=True) exposes
    me.phone = str(user_id)
    me.first_name = f"User{user_id}"
    me.last_name = ""
    me.username = None
    client.get_me = AsyncMock(return_value=me)
    client.session.save = MagicMock(return_value=session_string)
    return client


@pytest.fixture
def telegram(monkeypatch):
    """Mock Telegram clients; records the session strings sessions are restored from.

    A client created from a stored session string is already logged in, a
    fresh one becomes logged in when it signs in.
    """
    identities = {"account_a": (ACCOUNT_A_ID, "SESSION-OF-A"), "account_b": (ACCOUNT_B_ID, "SESSION-OF-B")}
    restored: dict[str, str | None] = {}

    def create_client(self, account, session_string=None):
        if session_string is not None:
            restored[account] = session_string
        user_id, fresh_session = identities[account]
        return _telegram_client(user_id, fresh_session, authorized=session_string is not None)

    monkeypatch.setattr(SessionManager, "_create_client", create_client)
    return restored


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="https://test")


async def _login(http: AsyncClient, account: str, phone: str) -> None:
    resp = await http.post(f"/api/auth/send-code/{account}", json={"phone": phone})
    assert resp.status_code == 200, resp.text
    resp = await http.post(f"/api/auth/submit-code/{account}", json={"code": "12345"})
    assert resp.status_code == 200, resp.text


async def _onboard(http: AsyncClient, accounts: tuple[str, ...] = ("account_a", "account_b")) -> str:
    resp = await http.post("/api/setup/credentials", json={"api_id": 4242, "api_hash": "user-hash"})
    assert resp.status_code == 200
    for index, account in enumerate(accounts):
        await _login(http, account, f"+1555000{index}{id(http) % 1000}")
    return http.cookies.get("session_id")


def _simulate_restart() -> None:
    uc._contexts.clear()


async def _rows(application: FastAPI) -> dict[str, dict]:
    async with aiosqlite.connect(application.state.db_path) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM user_sessions")
        return {row["session_token_hash"]: dict(row) for row in await cursor.fetchall()}


async def test_session_with_both_accounts_is_restored_after_a_restart(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard(http)
        _simulate_restart()

        status = await http.get("/api/auth/status")

    assert status.json()["account_a"]["name"] == f"User{ACCOUNT_A_ID}"
    assert status.json()["account_b"]["name"] == f"User{ACCOUNT_B_ID}"
    assert telegram == {"account_a": "SESSION-OF-A", "account_b": "SESSION-OF-B"}


async def test_key_id_is_fixed_at_setup_and_user_id_follows_account_a(multi_app, telegram):
    async with _http(multi_app) as http:
        await http.post("/api/setup/credentials", json={"api_id": 4242, "api_hash": "user-hash"})
        token = http.cookies.get("session_id")
        before = (await _rows(multi_app))[hash_token(token)]

        await _login(http, "account_a", "+15550001")
        await _login(http, "account_b", "+15550002")

    after = (await _rows(multi_app))[hash_token(token)]
    assert after["key_id"] == before["key_id"]
    assert after["user_id"] == ACCOUNT_A_ID
    assert after["encrypted_credentials"] == before["encrypted_credentials"]


async def test_a_fourth_login_of_the_same_account_ends_its_least_recent_session(multi_app, telegram, monkeypatch):
    monkeypatch.setenv("MAX_SESSIONS_PER_USER", "3")
    tokens = []
    for _ in range(4):
        async with _http(multi_app) as http:
            tokens.append(await _onboard(http, accounts=("account_a",)))

    rows = await _rows(multi_app)

    assert hash_token(tokens[0]) not in rows
    assert uc.get_context(tokens[0]) is None
    assert {hash_token(t) for t in tokens[1:]} == set(rows)


async def test_rows_from_before_key_id_keep_decrypting(multi_app, telegram, tmp_path, monkeypatch, init_db_at_version):
    """A row written by schema version 1 used ``user_id`` as the key id."""
    from app.crypto import derive_key, encrypt
    from app.database import init_db

    old_db = tmp_path / "from-version-1.db"
    monkeypatch.setenv("DB_PATH", str(old_db))
    monkeypatch.setattr("app.config._settings", None)
    await init_db_at_version(1)
    token = "legacy-session-token"
    key = derive_key(TEST_SERVER_SECRET, 999)
    async with aiosqlite.connect(old_db) as db:
        await db.execute(
            """INSERT INTO user_sessions
               (user_id, session_token_hash, encrypted_session_a, encrypted_credentials,
                encryption_version, created_at, last_active)
               VALUES (?, ?, ?, ?, 1, datetime('now'), datetime('now'))""",
            (
                999,
                hash_token(token),
                encrypt(b"LEGACY-SESSION", key),
                encrypt(b'{"api_id": 4242, "api_hash": "user-hash"}', key),
            ),
        )
        await db.commit()

    await init_db()
    async with _http(multi_app) as http:
        http.cookies.set("session_id", token)
        status = await http.get("/api/auth/status")

    assert status.json()["account_a"] is not None
    assert telegram["account_a"] == "LEGACY-SESSION"


async def test_logging_in_again_in_the_same_session_ends_no_other_session(multi_app, telegram, monkeypatch):
    monkeypatch.setenv("MAX_SESSIONS_PER_USER", "3")
    tokens = []
    for _ in range(2):
        async with _http(multi_app) as http:
            tokens.append(await _onboard(http, accounts=("account_a",)))
    async with _http(multi_app) as http:
        tokens.append(await _onboard(http, accounts=("account_a",)))
        await http.post("/api/auth/logout/account_a")

        await _login(http, "account_a", "+15559999")

    assert {hash_token(t) for t in tokens} == set(await _rows(multi_app))


async def test_logging_out_one_account_keeps_the_other_restorable(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard(http)
        await http.post("/api/auth/logout/account_a")
        _simulate_restart()

        status = await http.get("/api/auth/status")

    assert status.json()["account_a"] is None
    assert status.json()["account_b"]["name"] == f"User{ACCOUNT_B_ID}"
