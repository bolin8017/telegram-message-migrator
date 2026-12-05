"""Every route resolves the caller through one dependency.

After a process restart the in-memory registry is empty while the browser
still holds a valid cookie and the encrypted session is in SQLite. Any
authenticated route must then rebuild the context (clients, engine, live
forwarder), apply the session binding, and record activity.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.user_context as uc
from app.routes import auth, chats, live, transfer
from app.routes import setup as setup_routes
from app.routes import user as user_routes
from app.routes.auth import limiter
from app.telegram_client import SessionManager

from .conftest import TEST_API_HASH, TEST_API_ID, TEST_SERVER_SECRET

UA = "Browser/1.0"


@pytest.fixture(autouse=True)
def clean_auth_state():
    limiter._storage.reset()
    yield
    limiter._storage.reset()


@pytest.fixture
async def multi_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    application = FastAPI()
    for router in (auth, chats, transfer, live, setup_routes, user_routes):
        application.include_router(router.router)
    application.state.semaphore = asyncio.Semaphore(2)

    from app.database import init_db

    await init_db()
    return application


def _telegram_client(user_id: int = 111, *, authorized: bool = False) -> MagicMock:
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

    client.sign_in = AsyncMock(side_effect=sign_in)
    client.is_user_authorized = AsyncMock(side_effect=lambda: state["authorized"])
    me = MagicMock()
    me.id = user_id
    me.user_id = user_id  # what get_me(input_peer=True) exposes
    me.phone = "15550001"
    me.first_name = "Ada"
    me.last_name = ""
    me.username = None
    client.get_me = AsyncMock(return_value=me)
    client.session.save = MagicMock(return_value="STRING-SESSION")
    return client


def _http(application: FastAPI, ua: str = UA) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=application),
        base_url="https://test",
        headers={"user-agent": ua},
    )


async def _onboard_account_a(http: AsyncClient) -> None:
    resp = await http.post("/api/setup/credentials", json={"api_id": 4242, "api_hash": "user-hash"})
    assert resp.status_code == 200
    resp = await http.post("/api/auth/send-code/account_a", json={"phone": "+15550001"})
    assert resp.status_code == 200
    resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})
    assert resp.status_code == 200


def _simulate_restart() -> None:
    uc._contexts.clear()


@pytest.fixture
def telegram(monkeypatch):
    """Mock the Telegram clients SessionManagers create.

    A client created from a stored session string is already logged in, a
    fresh one becomes logged in when it signs in.
    """

    def create_client(self, account, session_string=None):
        return _telegram_client(authorized=session_string is not None)

    monkeypatch.setattr(SessionManager, "_create_client", create_client)


async def test_routes_rebuild_the_context_after_a_restart(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard_account_a(http)
        _simulate_restart()

        status = await http.get("/api/auth/status")
        engine = await http.get("/api/transfer/status")
        forwarder = await http.get("/api/live/status")

    assert status.json()["account_a"]["name"] == "Ada"
    assert status.json()["has_credentials"] is True
    assert engine.status_code == 200
    assert forwarder.status_code == 200


async def test_rebuild_refuses_a_different_user_agent(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard_account_a(http)
        cookie = http.cookies.get("session_id")
    _simulate_restart()

    async with _http(multi_app, ua="OtherBrowser/9.9") as other:
        other.cookies.set("session_id", cookie)
        resp = await other.get("/api/transfer/status")

    assert resp.status_code == 401
    assert uc.get_context(cookie) is None


async def test_engine_routes_enforce_the_session_binding(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard_account_a(http)
        cookie = http.cookies.get("session_id")

    async with _http(multi_app, ua="OtherBrowser/9.9") as other:
        other.cookies.set("session_id", cookie)
        resp = await other.post("/api/transfer/jobs/cancel")

    assert resp.status_code == 401


async def test_any_authenticated_request_records_activity(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard_account_a(http)
        ctx = uc.get_context(http.cookies.get("session_id"))
        long_ago = datetime.now(UTC) - timedelta(days=3)
        ctx.last_active = long_ago

        await http.get("/api/transfer/status")

    assert ctx.last_active > long_ago + timedelta(days=2)


async def test_concurrent_requests_rebuild_the_context_once(multi_app, telegram):
    async with _http(multi_app) as http:
        await _onboard_account_a(http)
        _simulate_restart()
        built: list[int] = []
        original_init = SessionManager.__init__

        def counting_init(self, api_id, api_hash, session_dir=None):
            built.append(api_id)
            original_init(self, api_id, api_hash, session_dir)

        with patch.object(SessionManager, "__init__", counting_init):
            responses = await asyncio.gather(*(http.get("/api/transfer/status") for _ in range(5)))

    assert [r.status_code for r in responses] == [200] * 5
    assert len(built) == 1


async def test_unknown_cookie_is_reported_as_logged_out_by_status(multi_app):
    async with _http(multi_app) as http:
        http.cookies.set("session_id", "no-such-session")
        status = await http.get("/api/auth/status")
        protected = await http.get("/api/transfer/status")

    assert status.status_code == 200
    assert status.json() == {"account_a": None, "account_b": None, "has_credentials": False}
    assert protected.status_code == 401
