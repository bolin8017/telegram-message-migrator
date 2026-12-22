import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from weakref import WeakKeyDictionary

from telethon import TelegramClient, errors, utils
from telethon.sessions import SQLiteSession
from telethon.tl import types
from telethon.tl.functions.channels import CreateChannelRequest
from telethon.tl.functions.messages import ExportChatInviteRequest, ImportChatInviteRequest

from .entities import ChatNotFoundError, resolve_chat

_CONNECT_TIMEOUT = 10.0  # seconds
_log = logging.getLogger(__name__)

AccountKey = Literal["account_a", "account_b"]


def opposite_account(account: AccountKey) -> AccountKey:
    """Return the other account key."""
    return "account_b" if account == "account_a" else "account_a"


_connecting: WeakKeyDictionary[TelegramClient, asyncio.Task] = WeakKeyDictionary()


async def connect(client: TelegramClient) -> None:
    """Connect a client, or leave it disconnected.

    Telethon's own connect() takes several steps. One that fails or is cut off
    after the first leaves a client that says it is connected but never gets
    an update, and that connect() does not repair.

    Jobs, live forwarding and requests share a client, so they share the
    attempt too: a caller that gives up waiting does not end it for the others.

    Raises:
        OSError: Telegram could not be reached (includes TimeoutError).
        RPCError: Telegram answered with an error.
    """
    attempt = _connecting.get(client)
    if attempt is None or attempt.done():
        attempt = _connecting[client] = asyncio.create_task(_connect(client))
        # Nobody may be waiting any more when it fails.
        attempt.add_done_callback(lambda task: task.cancelled() or task.exception())
    await asyncio.shield(attempt)


async def _connect(client: TelegramClient) -> None:
    try:
        await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT)
    except BaseException:
        await client.disconnect()
        raise


LOGIN_TTL_SECONDS = 15 * 60  # how long a requested login code can still be submitted


@dataclass
class PendingLogin:
    """A login between "code requested" and "signed in" for one account slot."""

    phone: str
    phone_code_hash: str  # never leaves the server
    created_at: float = field(default_factory=time.time)

    @property
    def expired(self) -> bool:
        return time.time() - self.created_at > LOGIN_TTL_SECONDS


@dataclass
class QrLogin:
    """A login by scanning a QR code with a Telegram app that is already logged in."""

    url: str  # what the QR code says; replaced when it expires, about every 30 seconds
    state: Literal["waiting", "password", "done", "expired", "failed"] = "waiting"
    task: asyncio.Task | None = None


# Telegram may report a scan just after the code's last second.
_QR_GRACE_SECONDS = 2


class SessionManager:
    """Manages two independent Telethon client sessions."""

    def __init__(self, api_id: int, api_hash: str, session_dir: Path | None = None) -> None:
        self._clients: dict[AccountKey, TelegramClient] = {}
        self._api_id = api_id
        self._api_hash = api_hash
        self._session_dir = session_dir  # None = use StringSession (multi-user)
        self._relay_group_id: int | None = None
        self._relay_entity_a = None
        self._relay_entity_b = None
        self._relay_lock = asyncio.Lock()
        self._pending_logins: dict[AccountKey, PendingLogin] = {}
        self._qr_logins: dict[AccountKey, QrLogin] = {}

    # ── Login in progress ─────────────────────────────

    def start_login(self, account: AccountKey, phone: str, phone_code_hash: str) -> None:
        """Remember a requested code; replaces any login in progress for the slot."""
        self._end_qr_login(account)
        self._pending_logins[account] = PendingLogin(phone=phone, phone_code_hash=phone_code_hash)

    def pending_login(self, account: AccountKey) -> PendingLogin | None:
        """The login in progress for the slot (expired or not), if any."""
        return self._pending_logins.get(account)

    def finish_login(self, account: AccountKey) -> None:
        self._pending_logins.pop(account, None)
        self._end_qr_login(account)

    async def start_qr_login(self, account: AccountKey) -> QrLogin:
        """Get a QR code to log in with, and wait for the scan in the background."""
        other_id = await self.get_account_id(opposite_account(account))
        # The account in the other slot cannot be logged in here as well.
        qr = await self.get_client(account).qr_login(ignored_ids=[other_id] if other_id else None)
        self.finish_login(account)
        login = self._qr_logins[account] = QrLogin(url=qr.url)
        login.task = asyncio.create_task(self._wait_for_scan(account, qr, login))
        return login

    def qr_login(self, account: AccountKey) -> QrLogin | None:
        return self._qr_logins.get(account)

    def _end_qr_login(self, account: AccountKey) -> None:
        login = self._qr_logins.pop(account, None)
        if login is not None and login.task is not None:
            login.task.cancel()

    async def _wait_for_scan(self, account: AccountKey, qr, login: QrLogin) -> None:
        """Keep a valid code on offer until it is scanned or the login has taken too long."""
        gives_up_at = time.monotonic() + LOGIN_TTL_SECONDS
        try:
            while True:
                valid_for = (qr.expires - datetime.now(UTC)).total_seconds()
                try:
                    await qr.wait(timeout=max(valid_for, 0) + _QR_GRACE_SECONDS)
                    login.state = "done"
                    return
                except TimeoutError:
                    if time.monotonic() > gives_up_at:
                        login.state = "expired"
                        return
                    await qr.recreate()
                    login.url = qr.url
        except errors.SessionPasswordNeededError:
            # Scanned; the account also has a password. submit-2fa takes it from here.
            self._pending_logins[account] = PendingLogin(phone="", phone_code_hash="")
            login.state = "password"
        except (errors.RPCError, OSError):
            _log.warning("QR login of %s ended with an error", account, exc_info=True)
            login.state = "done" if await self.login_went_through(account) else "failed"
        except (AttributeError, TypeError):
            # The notice of a scan was lost: asked for a new code, Telegram answers that
            # the login is complete, which Telethon does not expect there. End that login,
            # so that no forgotten device stays in the account, and start over.
            _log.warning("QR login of %s was completed unnoticed; logging out", account, exc_info=True)
            login.state = "failed"
            client = self._clients.pop(account, None)
            if client is not None:
                try:
                    await client.log_out()
                except (errors.RPCError, OSError):
                    _log.warning("Could not log %s out", account, exc_info=True)

    async def login_went_through(self, account: AccountKey) -> bool:
        """Whether an attempt to log in that raised an error succeeded all the same.

        Telethon sends more requests once Telegram has accepted a login, and
        an error in one of those looks like a failed login. Reporting it as
        one would leave the user with an account that is logged in and cannot
        be logged in.
        """
        client = self._clients.get(account)
        try:
            if client is None or not await client.is_user_authorized():
                return False
        except (errors.RPCError, OSError):
            return False
        await client.disconnect()  # the next use connects again, which repeats those requests
        return True

    def _create_client(self, account: AccountKey, session_string: str | None = None) -> TelegramClient:
        from .config import get_settings

        s = get_settings()
        if session_string:
            from telethon.sessions import StringSession

            session = StringSession(session_string)
        elif self._session_dir:
            self._session_dir.mkdir(parents=True, exist_ok=True)
            session = SQLiteSession(str(self._session_dir / account))
        else:
            from telethon.sessions import StringSession

            session = StringSession()  # empty new session
        return TelegramClient(
            session,
            self._api_id,
            self._api_hash,
            flood_sleep_threshold=s.flood_sleep_threshold,
            request_retries=s.request_retries,
            connection_retries=s.connection_retries,
            auto_reconnect=True,
            # Otherwise a request that Telegram failed to serve a few times in a row
            # raises a bare ValueError, which says nothing about what went wrong.
            raise_last_call_error=True,
        )

    def get_client(self, account: AccountKey, session_string: str | None = None) -> TelegramClient:
        if account not in self._clients:
            self._clients[account] = self._create_client(account, session_string)
        return self._clients[account]

    @property
    def relay_group_id(self) -> int | None:
        """The Telegram group ID used for relay forwarding, or None."""
        return self._relay_group_id

    @property
    def relay_entity_a(self):
        """The resolved relay group entity for Account A, or None."""
        return self._relay_entity_a

    def get_session_string(self, account: AccountKey) -> str | None:
        """Get the StringSession string for serialization/encryption."""
        client = self._clients.get(account)
        if client and hasattr(client.session, "save"):
            return client.session.save()
        return None

    async def is_authorized(self, account: AccountKey) -> bool:
        client = self.get_client(account)
        if not client.is_connected():
            await connect(client)
        return await client.is_user_authorized()

    async def logout(self, account: AccountKey) -> None:
        """Log the account out of Telegram and forget its client.

        The next login for the slot starts from a fresh client rather than
        reusing one whose session Telethon has just deleted.
        """
        self.finish_login(account)
        client = self._clients.pop(account, None)
        if client is not None:
            await client.log_out()

    async def get_account_id(self, account: AccountKey) -> int | None:
        """Telegram user id of the logged-in account, or None if not logged in.

        Telethon keeps the id after login, so this costs no request once known.
        """
        if not await self.is_authorized(account):
            return None
        me = await self.get_client(account).get_me(input_peer=True)
        return me.user_id if me else None

    async def get_user_info(self, account: AccountKey) -> dict | None:
        if not await self.is_authorized(account):
            return None
        me = await self.get_client(account).get_me()
        return {
            "phone": me.phone or "",
            "name": f"{me.first_name or ''} {me.last_name or ''}".strip(),
            "username": me.username,
        }

    async def connect_all(self) -> None:
        for account in ("account_a", "account_b"):
            client = self.get_client(account)
            if not client.is_connected():
                try:
                    await connect(client)
                except (OSError, errors.RPCError) as e:
                    _log.warning("Failed to connect %s on startup: %s", account, e)

    async def disconnect_all(self) -> None:
        for account in list(self._qr_logins):
            self._end_qr_login(account)
        for client in self._clients.values():
            if client.is_connected():
                await client.disconnect()
        self._clients.clear()
        self._pending_logins.clear()

    async def _relay_key(self) -> str | None:
        """What a relay group belongs to: the pair of Telegram accounts using it."""
        account_a = await self.get_account_id("account_a")
        account_b = await self.get_account_id("account_b")
        if account_a is None or account_b is None:
            return None
        return f"{account_a}:{account_b}"

    async def relay_chat_id(self) -> int | None:
        """Id of this account pair's relay group as chat lists show it, or None if it has none."""
        from .database import get_db, get_relay_group

        group_id = self._relay_group_id
        if group_id is None and (key := await self._relay_key()) is not None:
            db = await get_db()
            try:
                record = await get_relay_group(db, key)
            finally:
                await db.close()
            group_id = record["group_id"] if record else None
        return utils.get_peer_id(types.PeerChannel(group_id)) if group_id is not None else None

    async def relay_group_created_at(self) -> str | None:
        """When this account pair's relay group was created, or None if it has none."""
        from .database import get_db, get_relay_group

        key = await self._relay_key()
        if key is None:
            return None
        db = await get_db()
        try:
            record = await get_relay_group(db, key)
        finally:
            await db.close()
        return record["created_at"] if record else None

    async def ensure_relay_group(self):
        """Return (relay_entity_a, relay_entity_b), creating the group if needed.

        The group is remembered in the database under the account pair, so a
        later SessionManager for the same two accounts (after a restart, or in
        another browser session) finds it instead of creating one more.
        """
        from .config import get_settings
        from .database import delete_relay_group_record, get_db, get_relay_group, save_relay_group

        async with self._relay_lock:
            if self._relay_entity_a and self._relay_entity_b:
                return self._relay_entity_a, self._relay_entity_b

            source = self._clients.get("account_a")
            dest = self._clients.get("account_b")
            if not source or not dest:
                raise RuntimeError("Both accounts must be connected")
            key = await self._relay_key()
            if key is None:
                raise RuntimeError("Both accounts must be logged in")

            db = await get_db()
            try:
                if self._relay_group_id is None:
                    record = await get_relay_group(db, key)
                    if record:
                        self._relay_group_id = record["group_id"]

                entity_a = entity_b = None
                if self._relay_group_id is not None:
                    entity_a = await self._member_of(source, self._relay_group_id)
                    if entity_a is not None:
                        entity_b = await self._member_of(dest, self._relay_group_id)
                    else:
                        _log.info("Relay group %s is gone; creating a new one", self._relay_group_id)
                        self._relay_group_id = None
                        await delete_relay_group_record(db, key)

                if entity_a is None:
                    s = get_settings()
                    result = await source(CreateChannelRequest(title=s.relay_group_title, about="", megagroup=True))
                    self._relay_group_id = result.chats[0].id
                    # Record it before the join: if that fails, the group already
                    # exists and the next attempt must find it, not make another.
                    await save_relay_group(db, key, self._relay_group_id)
                    entity_a = await resolve_chat(source, types.PeerChannel(self._relay_group_id))

                if entity_b is None:
                    entity_b = await self._join_relay_group(source, dest, entity_a)

                self._relay_entity_a, self._relay_entity_b = entity_a, entity_b
                return entity_a, entity_b
            finally:
                await db.close()

    @staticmethod
    async def _member_of(client: TelegramClient, group_id: int):
        """The relay group as this account sees it, or None if the account is not in it."""
        try:
            entity = await resolve_chat(client, types.PeerChannel(group_id))
        except (ChatNotFoundError, errors.ChannelPrivateError, errors.ChannelInvalidError):
            return None
        return None if getattr(entity, "left", False) else entity

    async def _join_relay_group(self, source: TelegramClient, dest: TelegramClient, entity_a):
        """Bring the other account into the relay group with an invite link."""
        invite = await source(ExportChatInviteRequest(entity_a))
        try:
            await dest(ImportChatInviteRequest(invite.link.split("/")[-1].removeprefix("+")))
        except errors.UserAlreadyParticipantError:
            pass
        return await resolve_chat(dest, types.PeerChannel(self._relay_group_id))

    async def delete_relay_group(self) -> None:
        """Delete the relay group from Telegram and forget it, here and in the database."""
        from .database import delete_relay_group_record, get_db

        key = await self._relay_key()
        if self._relay_group_id and self._relay_entity_a:
            try:
                from telethon.tl.functions.channels import DeleteChannelRequest

                source = self._clients.get("account_a")
                if source:
                    await source.__call__(DeleteChannelRequest(self._relay_entity_a))
            except Exception:
                _log.error(
                    "Failed to delete relay group %s from Telegram; it is left behind in the account",
                    self._relay_group_id,
                    exc_info=True,
                )

        self._relay_group_id = None
        self._relay_entity_a = None
        self._relay_entity_b = None

        if key is not None:
            db = await get_db()
            try:
                await delete_relay_group_record(db, key)
            finally:
                await db.close()

    async def cleanup_relay_messages(self, message_ids: list[int]) -> None:
        """Best-effort batch delete messages from the relay group."""
        if not message_ids or not self._relay_entity_a:
            return
        try:
            from telethon.tl.functions.channels import DeleteMessagesRequest

            source = self._clients.get("account_a")
            if source:
                await source.__call__(DeleteMessagesRequest(self._relay_entity_a, message_ids))
        except Exception as e:
            _log.debug("Relay cleanup failed: %s", e)
