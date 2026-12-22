"""Live forwarding: monitor a source chat and forward/copy new messages in real-time."""

import asyncio
import logging

from telethon import errors as tg_errors
from telethon import events

from .config import get_settings
from .entities import ChatNotFoundError, has_shared_message_ids, resolve_chat
from .error_strategies import Strategy, classify
from .event_broadcaster import EventBroadcaster
from .message_copy import copy_message
from .rate_limiter import RateLimiter
from .telegram_client import connect

logger = logging.getLogger(__name__)

# A message that hits this many FloodWaits in a row is reported as failed.
_MAX_FLOOD_WAITS = 3

# Seconds between looks at the connections.
_CONNECTION_CHECK_INTERVAL = 30


class LiveForwarder(EventBroadcaster):
    """Monitors a source chat and forwards/copies incoming messages to a destination."""

    def __init__(self, session_manager=None) -> None:
        super().__init__()
        self._session_manager = session_manager
        self.active: bool = False
        self.source_chat_id: int = 0
        self.dest_entity = None
        self.source_entity_b = None
        self.mode: str = "forward"
        self.keyword_whitelist: list[str] = []
        self.keyword_blacklist: list[str] = []
        self.include_text: bool = True
        self.include_media: bool = True

        self.stats = {"forwarded": 0, "failed": 0, "skipped": 0}
        self.rate_limiter = RateLimiter()
        self._handler = None
        self._relay_a = None
        self._relay_b = None
        self._pending_relay_ids: list[int] = []
        self._incoming: asyncio.Queue = asyncio.Queue()  # events not forwarded yet; None ends the task
        self._forward_task: asyncio.Task | None = None
        self._stopped = asyncio.Event()  # set by stop(); wakes handlers waiting out a FloodWait
        self._connection_task: asyncio.Task | None = None

    async def start(
        self,
        source_chat_id: int,
        mode: str = "forward",
        target_type: str = "saved_messages",
        target_chat_id: int | None = None,
        include_text: bool = True,
        include_media: bool = True,
        keyword_whitelist: str = "",
        keyword_blacklist: str = "",
    ) -> None:
        if self.active:
            raise RuntimeError("Live forwarder already running")

        self.source_chat_id = source_chat_id
        self.mode = mode
        self.include_text = include_text
        self.include_media = include_media
        self.keyword_whitelist = [k.strip().lower() for k in keyword_whitelist.split(",") if k.strip()]
        self.keyword_blacklist = [k.strip().lower() for k in keyword_blacklist.split(",") if k.strip()]
        self.stats = {"forwarded": 0, "failed": 0, "skipped": 0}
        self.rate_limiter.reset()

        source_client = self._session_manager.get_client("account_a")
        dest_client = self._session_manager.get_client("account_b")

        # Resolve destination
        if target_type == "saved_messages":
            self.dest_entity = await dest_client.get_me()
        else:
            self.dest_entity = await resolve_chat(dest_client, target_chat_id)

        self._source_entity_a = await resolve_chat(source_client, source_chat_id)

        # Forwarding directly needs Account B to see the source chat, and to
        # know its messages by the same ids.
        self.source_entity_b = None
        effective_mode = mode
        if mode == "forward":
            if has_shared_message_ids(self._source_entity_a):
                try:
                    self.source_entity_b = await resolve_chat(dest_client, source_chat_id)
                except (ChatNotFoundError, tg_errors.RPCError):
                    logger.info("Account B cannot see the source chat")
            if self.source_entity_b is None:
                # Account A can forward to a relay group both accounts are in.
                try:
                    self._relay_a, self._relay_b = await self._session_manager.ensure_relay_group()
                    effective_mode = "relay_forward"
                    logger.info("Live forwarder using relay group")
                except Exception:
                    logger.warning("Relay unavailable, falling back to copy", exc_info=True)
                    effective_mode = "copy"
        self.mode = effective_mode

        incoming = self._incoming = asyncio.Queue()

        # Register Telethon event handler
        @source_client.on(events.NewMessage(chats=source_chat_id))
        async def on_new_message(event):
            incoming.put_nowait(event)

        self._handler = on_new_message
        self._stopped.clear()
        self.active = True
        self._connection_task = asyncio.create_task(self._keep_connected(source_client, dest_client))
        self._forward_task = asyncio.create_task(self._forward_incoming(incoming, dest_client))
        logger.info("Live forwarder started: chat %d → %s mode", source_chat_id, self.mode)
        self._broadcast_sync("live_started", {"source_chat_id": source_chat_id, "mode": self.mode})

    async def stop(self) -> None:
        if not self.active:
            return
        source_client = self._session_manager.get_client("account_a")
        if self._handler:
            source_client.remove_event_handler(self._handler)
            self._handler = None
        # The message in hand is finished, those behind it are dropped.
        while not self._incoming.empty():
            self._incoming.get_nowait()
        self._incoming.put_nowait(None)
        # Final relay cleanup
        if self._pending_relay_ids and self._session_manager:
            try:
                await self._session_manager.cleanup_relay_messages(self._pending_relay_ids)
            except Exception:
                logger.warning("Relay cleanup failed on stop", exc_info=True)
            finally:
                self._pending_relay_ids.clear()
        self.active = False
        self._stopped.set()
        if self._connection_task is not None:
            self._connection_task.cancel()
            self._connection_task = None
        logger.info("Live forwarder stopped. Stats: %s", self.stats)
        self._broadcast_sync("live_stopped", self.stats.copy())

    async def _keep_connected(self, source_client, dest_client) -> None:
        """Reconnect after an outage, for as long as forwarding is on.

        Telethon reconnects by itself a few times and then gives up. No new
        message would arrive after that, and nothing would say so.
        """
        behind = False  # messages arrived while the source account was offline
        while True:
            await self._sleep(_CONNECTION_CHECK_INTERVAL)
            if not self.active:
                return
            for client in (dest_client, source_client):
                try:
                    if not client.is_connected():
                        behind = behind or client is source_client
                        await connect(client)
                        logger.info("Live forwarder: connection to Telegram restored")
                    if behind and client is source_client:
                        await client.catch_up()  # asks for the messages missed meanwhile
                        behind = False
                except (OSError, tg_errors.RPCError) as exc:
                    strategy, reason = classify(exc)
                    logger.warning("Live forwarder: still no connection to Telegram (%s)", exc)
                    if strategy == Strategy.fail:  # logged out, for example: trying again does not help
                        self._broadcast_sync("live_error", {"error": reason, "fatal": True})
                        await self.stop()
                        return

    async def _forward_incoming(self, incoming: asyncio.Queue, dest_client) -> None:
        """Forward the messages in *incoming* one after another, until None is in it.

        Not in the event handler itself: Telethon cancels handlers that are
        still at work when a client is disconnected, and with them the
        messages that wait for the rate limiter.
        """
        while (event := await incoming.get()) is not None:
            try:
                await self._handle_message(event, dest_client)
            except Exception:
                # Errors of Telegram are dealt with there. This one must not
                # keep the messages after it from being forwarded.
                logger.exception("Live forward msg %d: unexpected error", event.message.id)
                self.stats["failed"] += 1
                self._broadcast_sync(
                    "live_error", {"message_id": event.message.id, "error": "Unexpected error", "fatal": False}
                )

    async def _handle_message(self, event, dest_client) -> None:
        msg = event.message

        # Skip service messages
        if msg.action:
            return

        # Type filters
        has_media = msg.media is not None
        has_text = bool(msg.text)
        if has_media and not has_text and not self.include_media:
            self.stats["skipped"] += 1
            return
        if has_text and not has_media and not self.include_text:
            self.stats["skipped"] += 1
            return

        # Keyword filters
        text_lower = (msg.text or "").lower()
        if self.keyword_whitelist and text_lower:
            if not any(k in text_lower for k in self.keyword_whitelist):
                self.stats["skipped"] += 1
                return
        if self.keyword_blacklist and text_lower:
            if any(k in text_lower for k in self.keyword_blacklist):
                self.stats["skipped"] += 1
                return

        # Rate limit
        op = (
            "relay_forward"
            if self.mode == "relay_forward"
            else ("forward" if self.mode == "forward" else ("copy_file" if has_media else "copy_text"))
        )
        await self.rate_limiter.acquire(op)

        # Transfer. A FloodWait is waited out and the message tried again; a
        # message is only given up on after _MAX_FLOOD_WAITS waits in a row.
        flood_waits = 0
        while True:
            try:
                await self._send(dest_client, msg)
                self.stats["forwarded"] += 1
                self._broadcast_sync("live_message", {"message_id": msg.id, "status": "done"})
                return
            except Exception as exc:
                if self.mode == "relay_forward" and isinstance(exc, tg_errors.ChatForwardsRestrictedError):
                    logger.warning("Source forbids forwarding, downgrading live forwarder to copy")
                    self.mode = "copy"
                    continue  # send this message again, as a copy

                strategy, reason = classify(exc)
                logger.warning("Live forward msg %d: %s → %s", msg.id, reason, strategy)

                if strategy == Strategy.pause:
                    flood_waits += 1
                    self._broadcast_sync("live_rate_limited", {"wait_seconds": exc.seconds})
                    self.rate_limiter.record_flood_wait()
                    if flood_waits < _MAX_FLOOD_WAITS:
                        await self._sleep(exc.seconds * get_settings().flood_extra_buffer)
                        if not self.active:
                            return  # stopped while waiting
                        continue
                    self.stats["failed"] += 1
                    self._broadcast_sync("live_error", {"message_id": msg.id, "error": reason, "fatal": False})
                elif strategy == Strategy.skip:
                    self.stats["skipped"] += 1
                    self._broadcast_sync("live_message", {"message_id": msg.id, "status": "skipped", "reason": reason})
                elif strategy == Strategy.fail:
                    self.stats["failed"] += 1
                    self._broadcast_sync("live_error", {"message_id": msg.id, "error": reason, "fatal": True})
                    await self.stop()
                else:
                    self.stats["failed"] += 1
                    self._broadcast_sync("live_error", {"message_id": msg.id, "error": reason, "fatal": False})
                return

    async def _send(self, dest_client, msg) -> None:
        """Deliver one message in the current mode."""
        if self.mode == "forward":
            await dest_client.forward_messages(self.dest_entity, msg.id, self.source_entity_b)
        elif self.mode == "relay_forward":
            source_client = self._session_manager.get_client("account_a")
            relay_result = await source_client.forward_messages(self._relay_a, msg.id, self._source_entity_a)
            # forward_messages returns a single Message for a single ID, not a list
            relay_msg_id = relay_result.id if not isinstance(relay_result, list) else relay_result[0].id
            self._pending_relay_ids.append(relay_msg_id)
            await dest_client.forward_messages(self.dest_entity, relay_msg_id, self._relay_b)
            # Threshold cleanup
            if len(self._pending_relay_ids) >= get_settings().live_relay_cleanup_threshold:
                await self._session_manager.cleanup_relay_messages(self._pending_relay_ids)
                self._pending_relay_ids.clear()
        else:
            await self._copy_message(dest_client, msg)

    async def _sleep(self, seconds: float) -> None:
        """Sleep that returns early when forwarding is stopped."""
        try:
            await asyncio.wait_for(self._stopped.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _copy_message(self, dest_client, msg) -> None:
        await copy_message(dest_client, self.dest_entity, msg)
