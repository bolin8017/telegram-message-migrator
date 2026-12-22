"""Telegram login belongs to the caller's session.

A login in progress (phone number and code hash between "send code" and
"submit code") is kept on the caller's own SessionManager, per account
slot. In multi-user mode that means the client is built from the API
credentials the user submitted, and nothing can be started without a
session. Asking for a code again simply replaces the login in progress.
"""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from telethon import errors

from app.middleware import hash_token
from app.routes import auth
from app.routes import setup as setup_routes
from app.routes.auth import limiter
from app.telegram_client import SessionManager

from .conftest import TEST_API_HASH, TEST_API_ID, TEST_SERVER_SECRET

PHONE = "+15550001"


@pytest.fixture(autouse=True)
def no_rate_limit():
    limiter._storage.reset()
    limiter.enabled = False
    yield
    limiter.enabled = True
    limiter._storage.reset()


def _telegram_client(*, authorized: bool = False) -> MagicMock:
    client = MagicMock()
    client.is_connected = MagicMock(return_value=True)
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.send_code_request = AsyncMock(side_effect=lambda phone: MagicMock(phone_code_hash=f"hash-for-{phone}"))
    state = {"authorized": authorized}

    async def sign_in(*args, **kwargs):
        state["authorized"] = True

    async def log_out():
        state["authorized"] = False

    client.sign_in = AsyncMock(side_effect=sign_in)
    client.log_out = AsyncMock(side_effect=log_out)
    client.is_user_authorized = AsyncMock(side_effect=lambda: state["authorized"])
    me = MagicMock()
    me.id = 111
    me.user_id = 111  # what get_me(input_peer=True) exposes
    me.phone = "15550001"
    me.first_name = "Ada"
    me.last_name = ""
    me.username = None
    client.get_me = AsyncMock(return_value=me)
    client.session.save = MagicMock(return_value="STRING-SESSION")
    return client


@pytest.fixture
def telegram(monkeypatch):
    """Mock the Telegram clients a SessionManager creates; records who built them."""
    made: list[tuple[int, str, MagicMock]] = []

    def create_client(self, account, session_string=None):
        client = _telegram_client()
        made.append((self._api_id, account, client))
        return client

    monkeypatch.setattr(SessionManager, "_create_client", create_client)
    return made


def _http(application: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="https://test")


# ── Multi-user mode ───────────────────────────────────────────────────


@pytest.fixture
async def multi_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "false")
    monkeypatch.setenv("SERVER_SECRET", TEST_SERVER_SECRET)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)

    application = FastAPI()
    application.include_router(auth.router)
    application.include_router(setup_routes.router)

    from app.database import init_db

    await init_db()
    application.state.db_path = str(tmp_path / "test.db")
    return application


async def _setup(http: AsyncClient, api_id: int = 4242) -> str:
    resp = await http.post("/api/setup/credentials", json={"api_id": api_id, "api_hash": "user-hash"})
    assert resp.status_code == 200
    return http.cookies.get("session_id")


async def test_login_uses_the_api_credentials_the_user_submitted(multi_app, telegram):
    async with _http(multi_app) as http:
        await _setup(http, api_id=4242)

        resp = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert resp.status_code == 200
    assert [(api_id, account) for api_id, account, _ in telegram] == [(4242, "account_a")]
    telegram[0][2].send_code_request.assert_awaited_once_with(PHONE)


async def test_send_code_without_a_session_is_refused_before_touching_telegram(multi_app, telegram):
    async with _http(multi_app) as http:
        resp = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert resp.status_code == 401
    assert telegram == []


async def test_completed_login_is_stored_in_the_callers_session(multi_app, telegram):
    async with _http(multi_app) as http:
        token = await _setup(http)
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

        resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})
        status = await http.get("/api/auth/status")

    assert resp.json()["status"] == "success"
    assert "warning" not in resp.json()
    assert status.json()["account_a"]["name"] == "Ada"
    assert await _stored_session(multi_app, token) is not None


async def test_a_login_that_cannot_be_stored_is_undone(multi_app, telegram):
    """Either the login is in the session row, or the account is not logged in."""
    from app import database

    async def broken(*args, **kwargs):
        raise OSError("disk full")

    async with _http(multi_app) as http:
        await _setup(http)
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        working = database.update_session_data
        database.update_session_data = broken
        try:
            resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})
        finally:
            database.update_session_data = working
        status = await http.get("/api/auth/status")

    assert resp.status_code == 500
    assert "could not be saved" in resp.json()["detail"]
    assert status.json()["account_a"] is None
    telegram[0][2].log_out.assert_awaited_once()


async def test_asking_for_a_code_again_replaces_the_login_in_progress(multi_app, telegram):
    async with _http(multi_app) as http:
        await _setup(http)
        first = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        second = await http.post("/api/auth/send-code/account_a", json={"phone": "+15550002"})

        await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert (first.status_code, second.status_code) == (200, 200)
    telegram[0][2].sign_in.assert_awaited_once_with("+15550002", "12345", phone_code_hash="hash-for-+15550002")


async def test_two_sessions_can_log_in_with_the_same_phone_number(multi_app, telegram):
    async with _http(multi_app) as one, _http(multi_app) as two:
        await _setup(one)
        await _setup(two)

        first = await one.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        second = await two.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert (first.status_code, second.status_code) == (200, 200)


async def test_submit_code_without_asking_for_one_is_refused(multi_app, telegram):
    async with _http(multi_app) as http:
        await _setup(http)

        resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert resp.status_code == 400


async def test_a_login_in_progress_expires_after_fifteen_minutes(multi_app, telegram, monkeypatch):
    async with _http(multi_app) as http:
        await _setup(http)
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        started = time.time()
        monkeypatch.setattr(time, "time", lambda: started + 16 * 60)

        resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert resp.status_code == 400
    assert "expired" in resp.json()["detail"].lower()


async def test_two_factor_login_completes_with_the_password(multi_app, telegram):
    async with _http(multi_app) as http:
        await _setup(http)
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        client = telegram[0][2]
        complete = client.sign_in.side_effect
        client.sign_in.side_effect = errors.SessionPasswordNeededError(request=None)
        needs_password = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})
        client.sign_in.side_effect = complete

        done = await http.post("/api/auth/submit-2fa/account_a", json={"password": "hunter2"})

    assert needs_password.json() == {"status": "2fa_required"}
    assert done.json()["status"] == "success"
    client.sign_in.assert_awaited_with(password="hunter2")


async def test_two_factor_password_without_a_login_in_progress_is_refused(multi_app, telegram):
    async with _http(multi_app) as http:
        await _setup(http)

        resp = await http.post("/api/auth/submit-2fa/account_a", json={"password": "hunter2"})

    assert resp.status_code == 400


async def test_rejected_api_credentials_are_reported_as_such(multi_app, telegram, monkeypatch):
    def create_rejecting_client(self, account, session_string=None):
        client = _telegram_client()
        client.send_code_request = AsyncMock(side_effect=errors.ApiIdInvalidError(request=None))
        return client

    monkeypatch.setattr(SessionManager, "_create_client", create_rejecting_client)
    async with _http(multi_app) as http:
        await _setup(http)

        resp = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert resp.status_code == 422
    assert "api" in resp.json()["detail"].lower()


# ── Single-user mode ──────────────────────────────────────────────────


@pytest.fixture
def single_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SINGLE_USER_MODE", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", TEST_API_ID)
    monkeypatch.setenv("TELEGRAM_API_HASH", TEST_API_HASH)

    application = FastAPI()
    application.include_router(auth.router)
    application.state.session_manager = SessionManager(
        api_id=int(TEST_API_ID), api_hash=TEST_API_HASH, session_dir=tmp_path / "sessions"
    )
    return application


async def test_single_user_login_needs_no_extra_cookie(single_app, telegram):
    async with _http(single_app) as http:
        sent = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        http.cookies.clear()

        done = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert sent.status_code == 200
    assert done.json()["status"] == "success"
    assert done.json()["user"]["name"] == "Ada"


async def test_an_abandoned_login_does_not_block_the_phone_number(single_app, telegram, monkeypatch):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        started = time.time()
        monkeypatch.setattr(time, "time", lambda: started + 20 * 60)

        again = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert again.status_code == 200


async def test_sending_a_code_for_an_account_that_is_logged_in_is_refused(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

        resp = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert resp.status_code == 409


# ── Errors reported by Telegram ───────────────────────────────────────


def _accepted_then(client: MagicMock, error: Exception) -> None:
    """Telegram accepts the login, and a request after it fails."""
    accept = client.sign_in.side_effect

    async def sign_in(*args, **kwargs):
        await accept(*args, **kwargs)
        raise error

    client.sign_in = AsyncMock(side_effect=sign_in)


async def _stored_session(application: FastAPI, token: str) -> bytes | None:
    async with aiosqlite.connect(application.state.db_path) as db:
        cursor = await db.execute(
            "SELECT encrypted_session_a FROM user_sessions WHERE session_token_hash = ?", (hash_token(token),)
        )
        return (await cursor.fetchone())[0]


def _client_of(telegram) -> MagicMock:
    return telegram[0][2]


async def test_invalid_phone_number_is_a_validation_error(single_app, telegram):
    async with _http(single_app) as http:
        await http.get("/api/auth/status")
        _client_of(telegram).send_code_request = AsyncMock(side_effect=errors.PhoneNumberInvalidError(request=None))

        resp = await http.post("/api/auth/send-code/account_a", json={"phone": "invalid"})

    assert resp.status_code == 422
    assert resp.json()["detail"] == "Invalid phone number"


async def test_flood_wait_on_send_code_reports_the_wait(single_app, telegram):
    async with _http(single_app) as http:
        await http.get("/api/auth/status")
        _client_of(telegram).send_code_request = AsyncMock(side_effect=errors.FloodWaitError(request=None, capture=120))

        resp = await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert resp.status_code == 429
    assert resp.json()["wait_seconds"] == 120


async def test_wrong_code_keeps_the_login_in_progress(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        client = _client_of(telegram)
        complete = client.sign_in.side_effect
        client.sign_in.side_effect = errors.PhoneCodeInvalidError(request=None)
        wrong = await http.post("/api/auth/submit-code/account_a", json={"code": "00000"})
        client.sign_in.side_effect = complete

        right = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert wrong.status_code == 422
    assert right.json()["status"] == "success"


async def test_expired_code_ends_the_login_in_progress(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        _client_of(telegram).sign_in.side_effect = errors.PhoneCodeExpiredError(request=None)
        expired = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

        after = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert expired.status_code == 422
    assert after.status_code == 400


async def test_wrong_two_factor_password_is_a_validation_error(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        _client_of(telegram).sign_in.side_effect = errors.PasswordHashInvalidError(request=None)

        resp = await http.post("/api/auth/submit-2fa/account_a", json={"password": "wrong"})

    assert resp.status_code == 422
    assert resp.json()["detail"] == "Incorrect 2FA password"


async def test_flood_wait_on_two_factor_reports_the_wait(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        _client_of(telegram).sign_in.side_effect = errors.FloodWaitError(request=None, capture=300)

        resp = await http.post("/api/auth/submit-2fa/account_a", json={"password": "pw"})

    assert resp.status_code == 429
    assert resp.json()["wait_seconds"] == 300


@pytest.mark.parametrize("error", [ConnectionError("lost"), errors.InterdcCallErrorError(request=None, capture=2)])
async def test_a_login_that_telegram_accepted_counts_even_if_an_error_follows(multi_app, telegram, error):
    """Telethon asks for more once the login is accepted. Otherwise the account is logged in and the user stuck."""
    async with _http(multi_app) as http:
        token = await _setup(http)
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        _accepted_then(_client_of(telegram), error)

        resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert (resp.json()["status"], resp.json()["user"]["name"]) == ("success", "Ada")
    assert await _stored_session(multi_app, token) is not None


async def test_a_connection_lost_before_the_login_is_reported(single_app, telegram):
    async with _http(single_app) as http:
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        _client_of(telegram).sign_in.side_effect = ConnectionError("lost")

        resp = await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})

    assert (resp.status_code, resp.json()["detail"]) == (502, "Cannot connect to Telegram. Please try again.")


# ── Login by QR code ──────────────────────────────────────────────────


class _QrCode:
    """Telethon's QRLogin: a code that is scanned, or not, as the test says."""

    def __init__(self, client: MagicMock) -> None:
        self._client = client
        self.codes = 0
        self.scan: asyncio.Future = asyncio.get_running_loop().create_future()
        self.recreate_error: Exception | None = None

    @property
    def url(self) -> str:
        return f"tg://login?token={self.codes}"

    @property
    def expires(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=30)

    async def recreate(self) -> None:
        if self.recreate_error:
            raise self.recreate_error
        self.codes += 1

    async def wait(self, timeout: float) -> None:
        await asyncio.shield(self.scan)
        await self._client.sign_in()

    async def happens(self, outcome: Exception | None) -> None:
        """The phone scans the code (None), or the wait ends with *outcome*."""
        await asyncio.sleep(0.01)  # the background task begins to wait
        scan, self.scan = self.scan, asyncio.get_running_loop().create_future()
        if outcome is None:
            scan.set_result(None)
        else:
            scan.set_exception(outcome)
        await asyncio.sleep(0.01)  # and goes on


@pytest.fixture
def qr_codes(telegram, monkeypatch) -> list[_QrCode]:
    """The codes asked for, in order."""
    made: list[_QrCode] = []
    create_client = SessionManager._create_client

    def with_qr_login(self, account, session_string=None):
        client = create_client(self, account, session_string)

        async def qr_login(ignored_ids=None):
            code = _QrCode(client)
            code.ignored_ids = ignored_ids
            made.append(code)
            return code

        client.qr_login = AsyncMock(side_effect=qr_login)
        return client

    monkeypatch.setattr(SessionManager, "_create_client", with_qr_login)
    return made


async def test_scanning_the_code_logs_in_and_stores_the_login(multi_app, qr_codes):
    async with _http(multi_app) as http:
        token = await _setup(http)
        offered = await http.post("/api/auth/qr/account_a")
        waiting = await http.post("/api/auth/qr/account_a/check")

        await qr_codes[0].happens(None)
        done = await http.post("/api/auth/qr/account_a/check")

    assert offered.json() == waiting.json() == {"status": "waiting", "url": "tg://login?token=0"}
    assert done.json()["status"] == "success"
    assert done.json()["user"]["name"] == "Ada"
    assert await _stored_session(multi_app, token) is not None


async def test_a_scan_is_not_lost_when_the_page_is_reloaded(multi_app, qr_codes):
    async with _http(multi_app) as http:
        token = await _setup(http)
        await http.post("/api/auth/qr/account_a")
        await qr_codes[0].happens(None)

        status = await http.get("/api/auth/status")

    assert status.json()["account_a"]["name"] == "Ada"
    assert await _stored_session(multi_app, token) is not None


async def test_a_scan_that_telegram_accepted_counts_even_if_an_error_follows(multi_app, telegram, qr_codes):
    async with _http(multi_app) as http:
        token = await _setup(http)
        await http.post("/api/auth/qr/account_a")
        _accepted_then(_client_of(telegram), ConnectionError("lost"))
        await qr_codes[0].happens(None)

        checked = await http.post("/api/auth/qr/account_a/check")

    assert checked.json()["status"] == "success"
    assert await _stored_session(multi_app, token) is not None


async def test_an_expired_code_is_replaced_by_a_new_one(single_app, qr_codes):
    async with _http(single_app) as http:
        await http.post("/api/auth/qr/account_a")

        await qr_codes[0].happens(TimeoutError())
        waiting = await http.post("/api/auth/qr/account_a/check")

    assert waiting.json() == {"status": "waiting", "url": "tg://login?token=1"}


async def test_codes_are_not_renewed_forever(single_app, qr_codes, monkeypatch):
    async with _http(single_app) as http:
        monkeypatch.setattr("app.telegram_client.LOGIN_TTL_SECONDS", -1)
        await http.post("/api/auth/qr/account_a")

        await qr_codes[0].happens(TimeoutError())
        expired = await http.post("/api/auth/qr/account_a/check")

    assert expired.status_code == 400
    assert "not scanned in time" in expired.json()["detail"]


async def test_a_scanned_account_with_a_password_asks_for_it(single_app, telegram, qr_codes):
    async with _http(single_app) as http:
        await http.post("/api/auth/qr/account_a")
        await qr_codes[0].happens(errors.SessionPasswordNeededError(request=None))
        needs_password = await http.post("/api/auth/qr/account_a/check")

        done = await http.post("/api/auth/submit-2fa/account_a", json={"password": "hunter2"})

    assert needs_password.json() == {"status": "2fa_required"}
    assert done.json()["status"] == "success"
    _client_of(telegram).sign_in.assert_awaited_once_with(password="hunter2")


async def test_a_login_completed_unnoticed_is_ended_and_can_be_repeated(single_app, telegram, qr_codes):
    """Telegram says "logged in" where Telethon expects a new code: no device may stay behind."""
    async with _http(single_app) as http:
        await http.post("/api/auth/qr/account_a")
        qr_codes[0].recreate_error = AttributeError("'LoginTokenSuccess' object has no attribute 'token'")
        await qr_codes[0].happens(TimeoutError())
        failed = await http.post("/api/auth/qr/account_a/check")

        again = await http.post("/api/auth/qr/account_a")

    assert failed.status_code == 400
    telegram[0][2].log_out.assert_awaited_once()
    assert again.json()["status"] == "waiting"


async def test_the_account_in_the_other_slot_is_not_accepted(single_app, qr_codes):
    async with _http(single_app) as http:
        await http.post("/api/auth/qr/account_a")
        await qr_codes[0].happens(None)
        await http.post("/api/auth/qr/account_a/check")

        await http.post("/api/auth/qr/account_b")

    assert (qr_codes[0].ignored_ids, qr_codes[1].ignored_ids) == (None, [111])


async def test_asking_for_a_code_by_phone_ends_the_qr_login(single_app, qr_codes):
    async with _http(single_app) as http:
        await http.post("/api/auth/qr/account_a")
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

        check = await http.post("/api/auth/qr/account_a/check")

    assert check.status_code == 400


async def test_a_qr_login_needs_a_session(multi_app, telegram):
    async with _http(multi_app) as http:
        offered = await http.post("/api/auth/qr/account_a")

    assert offered.status_code == 401
    assert telegram == []


# ── The site's own API credentials ────────────────────────────────────


@pytest.fixture
def site_offers_credentials(monkeypatch, multi_app):
    monkeypatch.setenv("OFFER_SITE_CREDENTIALS", "true")
    monkeypatch.setenv("TELEGRAM_API_ID", "777")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hash-of-the-site")
    monkeypatch.setattr("app.config._settings", None)  # read them again


async def test_a_visitor_can_log_in_with_the_credentials_of_the_site(site_offers_credentials, multi_app, telegram):
    async with _http(multi_app) as http:
        mode = await http.get("/api/setup/mode")
        accepted = await http.post("/api/setup/site-credentials")
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})

    assert mode.json() == {"single_user_mode": False, "site_credentials": True}
    assert accepted.status_code == 200
    assert "hash-of-the-site" not in mode.text + accepted.text
    assert telegram[0][0] == 777


async def test_a_session_with_the_sites_credentials_survives_a_restart(site_offers_credentials, multi_app, telegram):
    from app.user_context import _contexts

    async with _http(multi_app) as http:
        await http.post("/api/setup/site-credentials")
        await http.post("/api/auth/send-code/account_a", json={"phone": PHONE})
        await http.post("/api/auth/submit-code/account_a", json={"code": "12345"})
        _contexts.clear()
        before = len(telegram)

        await http.get("/api/auth/status")

    assert [api_id for api_id, _account, _client in telegram[before:]] == [777]


async def test_the_sites_hash_is_not_copied_into_the_sessions(site_offers_credentials, multi_app, telegram):
    from app.crypto import decrypt, derive_key

    async with _http(multi_app) as http:
        await http.post("/api/setup/site-credentials")

    async with aiosqlite.connect(multi_app.state.db_path) as db:
        cursor = await db.execute("SELECT encrypted_credentials, key_id FROM user_sessions")
        blob, key_id = await cursor.fetchone()
    assert decrypt(blob, derive_key(TEST_SERVER_SECRET, key_id)) == b'{"site": true}'


async def test_the_sites_credentials_are_not_offered_by_default(site_offers_credentials, multi_app, monkeypatch):
    monkeypatch.delenv("OFFER_SITE_CREDENTIALS")
    async with _http(multi_app) as http:
        mode = await http.get("/api/setup/mode")
        refused = await http.post("/api/setup/site-credentials")

    assert mode.json()["site_credentials"] is False
    assert refused.status_code == 404
    assert http.cookies.get("session_id") is None


def test_offering_credentials_the_site_does_not_have_is_a_configuration_error(monkeypatch, capsys):
    from app.config import Settings, validate_settings_for_mode

    settings = Settings(
        _env_file=None,
        single_user_mode=False,
        server_secret=TEST_SERVER_SECRET,
        offer_site_credentials=True,
        telegram_api_id=None,
        telegram_api_hash=None,
    )
    with pytest.raises(SystemExit):
        validate_settings_for_mode(settings)

    assert "OFFER_SITE_CREDENTIALS" in capsys.readouterr().err
