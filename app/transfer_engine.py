import asyncio
import logging
import sqlite3
import time
import uuid
from array import array
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from telethon import errors as tg_errors
from telethon import utils
from telethon.tl import functions, types

from .config import get_settings
from .database import (
    adopt_unrouted_transfers,
    create_transfer,
    get_created_chat,
    get_db,
    get_dest_msg_id_for_route,
    get_done_msg_ids_for_route,
    get_processed_msg_ids,
    get_recent_sends,
    is_transfer_destination,
    record_message,
    set_transfer_destination,
    set_transfer_route,
    update_transfer_status,
)
from .entities import ChatNotFoundError, has_shared_message_ids, resolve_chat
from .error_strategies import ACCOUNT_ERRORS, LOGIN_ERRORS, Strategy, classify
from .event_broadcaster import EventBroadcaster
from .message_copy import copy_messages, is_file
from .models import TargetType, TransferJobCreate, TransferProgress, TransferStatus
from .rate_limiter import RateLimiter
from .telegram_client import connect, opposite_account

logger = logging.getLogger(__name__)


# How one message ended, as recorded in the database.
_DONE = "done"
_SKIPPED = "skipped"
_FAILED = "failed"

# What an attempt to send a unit (one message, or one album) led to.
_SETTLED = "settled"  # every message of the unit has an outcome
_CANCELLED = "cancelled"  # the job was cancelled while the unit was in hand; nothing is recorded
_TRY_AGAIN = "try_again"  # the job switched mode, or must read the messages again
_SPLIT = "split"  # Telegram refused the album as a whole; send its messages one by one

_GONE = "Message ID invalid or deleted"

# Waiting for a lost connection: seconds between attempts, doubling up to the maximum.
_RECONNECT_DELAY = 5
_RECONNECT_DELAY_MAX = 300
# A connection lost again within this many seconds counts as the same outage: the delay goes on growing.
_STABLE_AFTER = 60

# Copy mode reads message objects again in id ranges of this many planned
# messages, so at most this many are in memory at a time.
_COPY_WINDOW = 200

# The file must be asked for again: what a message says about its files is valid for a while only.
_REFERENCE_ERRORS = (
    tg_errors.FileReferenceExpiredError,
    tg_errors.FileReferenceInvalidError,
    tg_errors.FileReferenceEmptyError,
)

_TITLE_LIMIT = 128  # Telegram's limit for the name of a group or channel

_MAX_ATTEMPTS = 3  # of a request that fails for a reason that may pass

_RECENT_CHATS = 50  # how far down the chat list a chat created a moment ago is looked for (pinned chats come first)

_ALBUM_LIMIT = 10  # Telegram's limit of photos, videos or files in one album


class _Route(NamedTuple):
    """Where a job reads from and writes to: what "already transferred" is decided by."""

    source_account_id: int
    source_chat_id: int
    dest_account_id: int
    target_type: str
    dest_chat_id: int | None
    owner_user_id: int | None


class _Planned(NamedTuple):
    """One message the job will transfer."""

    index: int  # position in the plan
    id: int
    has_file: bool  # carries a file (decides the rate-limit bucket in copy mode)
    file_size: int  # bytes; 0 when there is no file


class _Plan:
    """The ids of the messages to transfer, oldest first, with what the loop needs per message.

    Held in arrays (about 33 bytes per message) instead of Telethon objects
    (kilobytes each): a plan for a million messages fits in tens of megabytes.
    """

    def __init__(self) -> None:
        self.ids = array("q")
        self._sizes = array("q")
        self._dates = array("q")  # unix seconds, 0 if unknown
        self._albums = array("q")  # Telegram's grouped_id, 0 for a message that is not in an album
        self._has_file = bytearray()

    def add(self, msg_id: int, has_file: bool, file_size: int, date: datetime | None, album: int | None = None) -> None:
        self.ids.append(msg_id)
        self._albums.append(album or 0)
        self._has_file.append(1 if has_file else 0)
        self._sizes.append(file_size)
        self._dates.append(int(date.timestamp()) if date else 0)

    def reverse(self) -> None:
        for column in (self.ids, self._sizes, self._dates, self._albums, self._has_file):
            column.reverse()

    def truncate(self, length: int) -> None:
        for column in (self.ids, self._sizes, self._dates, self._albums, self._has_file):
            del column[length:]

    def date_of(self, index: int) -> datetime | None:
        seconds = self._dates[index]
        return datetime.fromtimestamp(seconds, UTC) if seconds else None

    def __len__(self) -> int:
        return len(self.ids)

    def __getitem__(self, index: int) -> _Planned:
        return _Planned(index, self.ids[index], bool(self._has_file[index]), self._sizes[index])

    def units(self) -> Iterator[list[_Planned]]:
        """The plan in sending order: single messages, and albums as one unit each."""
        start = 0
        while start < len(self):
            album = self._albums[start]
            end = start + 1
            while album and end < len(self) and end - start < _ALBUM_LIMIT and self._albums[end] == album:
                end += 1
            yield [self[i] for i in range(start, end)]
            start = end


def _one_or_many(ids: list[int]) -> int | list[int]:
    return ids[0] if len(ids) == 1 else ids


def _new_ids(ids: list[int], sent) -> dict[int, int | None]:
    """Pair the ids asked for with the messages Telegram created.

    An id that is missing from the result belongs to a message that no longer
    exists: for a list, Telethon returns None in its place.
    """
    if len(ids) == 1 and not isinstance(sent, list):
        return {ids[0]: getattr(sent, "id", None)}
    return {msg_id: msg.id for msg_id, msg in zip(ids, sent) if msg is not None}


def _keywords(value: str) -> list[str]:
    return [k.strip().lower() for k in value.split(",") if k.strip()] if value else []


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_missing_reply_target(exc: Exception) -> bool:
    if isinstance(exc, tg_errors.MsgIdInvalidError):
        return True
    return isinstance(exc, tg_errors.BadRequestError) and "REPLY_MESSAGE_ID_INVALID" in str(exc)


class _TransferCancelled(Exception):
    """Raised from a progress callback to abort a download or upload on cancel."""


class TransferEngine(EventBroadcaster):
    """Executes a message transfer job with pause/cancel support."""

    def __init__(
        self,
        session_manager=None,
        semaphore=None,
        max_messages: int | None = None,
        persist_checkpoints: bool = True,
    ) -> None:
        super().__init__()
        self._session_manager = session_manager
        self._semaphore = semaphore
        self._max_messages = max_messages
        self._persist_checkpoints = persist_checkpoints

        self.job_id: str = ""
        self.config: TransferJobCreate | None = None
        self.status: TransferStatus = TransferStatus.pending
        self.progress = TransferProgress()
        self.rate_limiter = RateLimiter()

        # The last job ended because of something about an account, not about its chat.
        self.account_error = False  # the job failed because an account no longer works
        self.crashed = False  # the job failed because of this server, not of Telegram

        self._task: asyncio.Task | None = None
        self._starting = asyncio.Lock()  # held while start() is at work: the task does not exist yet
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # not paused initially
        self._cancelled = False
        self._cancel_event = asyncio.Event()
        # True while a message is being sent. Cancel never interrupts that
        # step from outside: whether the message arrived would be unknown.
        self._in_transfer = False
        self._started = False  # the job task has begun executing
        self._has_slot = False  # holds one of the instance's job slots (see _take_slot)
        self._owner_user_id: int | None = None  # hosted user the current job belongs to
        self._effective_mode: str = "forward"
        # The relay group as the source and as the destination account see it.
        self._relay_source = None
        self._restored_at = float("-inf")  # time.monotonic() when a lost connection was last back
        self._reconnect_delay = _RECONNECT_DELAY
        self._relay_dest = None
        self._pending_relay_ids: list[int] = []
        self._clients: tuple = ()  # the source and the destination account's client
        self._source_entity_a = None  # the source chat as the source account sees it
        self._source_entity_b = None  # and as the destination account sees it, if it does
        self._route: _Route | None = None
        # Copy mode: whether the destination account may send files Telegram
        # already has instead of having them downloaded and uploaded again.
        self._copy_by_reference = True
        # Copy mode: message objects of the id range currently being copied.
        self._window: dict[int, object] = {}
        self._window_ids: set[int] = set()
        self._author_names: dict[int, str] = {}  # by Telegram id, of writers that had to be looked up

    # ── SSE broadcasting ──────────────────────────────

    def subscribe(self) -> asyncio.Queue:
        q = super().subscribe()
        # Replay current state for late-joining subscribers (fixes race condition
        # where the task sends events before the SSE connection is established)
        if self.status != TransferStatus.pending:
            q.put_nowait({"type": "progress", "data": self.progress.model_dump()})
        if self.status in (TransferStatus.completed, TransferStatus.failed, TransferStatus.cancelled):
            q.put_nowait({"type": f"job_{self.status.value}", "data": self._summary()})
        return q

    def _summary(self) -> dict:
        """What a finished job reports: counts, and what it left untransferred."""
        summary = {
            "total": self.progress.total_messages,
            "transferred": self.progress.transferred_count,
            "failed": self.progress.failed_count,
            "skipped": self.progress.skipped_count,
            "elapsed": round(self.progress.elapsed_seconds, 1),
            "remaining": self.progress.remaining_count,
            "remaining_from": self.progress.remaining_from,
            "already_transferred": self.progress.already_transferred_count,
        }
        if self.status == TransferStatus.failed:
            summary["error"] = self.progress.last_error or "Unknown error"
        return summary

    # ── Job lifecycle ─────────────────────────────────

    @property
    def is_running(self) -> bool:
        """True from the start of a job until its task has finished."""
        return self._starting.locked() or (self._task is not None and not self._task.done())

    async def wait(self) -> None:
        """Wait until the job has ended, however it ends."""
        async with self._starting:
            pass  # a job that is only being started has no task to wait for yet
        if self._task is not None:
            await asyncio.wait({self._task})

    async def start(
        self,
        config: TransferJobCreate,
        owner_user_id: int | None = None,
        *,
        job_id: str | None = None,
        keep_pace: bool = False,
    ) -> str:
        """Start a job. *owner_user_id* is the hosted user it belongs to (None: single-user).

        A queue gives the *job_id* it has recorded the job under, and keeps
        the pace of the chat before (*keep_pace*): cooldowns and slowdowns
        after a FloodWait carry over.
        """
        # Guard against concurrent jobs
        if self.is_running:
            raise RuntimeError("A transfer is already in progress")
        async with self._starting:
            return await self._start(config, owner_user_id, job_id, keep_pace)

    async def _start(
        self, config: TransferJobCreate, owner_user_id: int | None, job_id: str | None, keep_pace: bool
    ) -> str:
        self.job_id = job_id or uuid.uuid4().hex
        self.account_error = False
        self.crashed = False
        self._owner_user_id = owner_user_id
        self.config = config
        self.status = TransferStatus.pending
        self.progress = TransferProgress()
        if not keep_pace:
            self.rate_limiter.reset()
        self._cancelled = False
        self._cancel_event.clear()
        self._in_transfer = False
        self._started = False
        self._window = {}
        self._window_ids = set()
        self._author_names = {}
        self._relay_source = self._relay_dest = None  # depend on the direction of the job
        self._no_relay_group = False
        self._source_entity_a = self._source_entity_b = None
        self._route = None
        self._copy_by_reference = True
        self._pause_event.set()
        self._effective_mode = config.mode.value

        if self._persist_checkpoints:
            db = await get_db()
            try:
                if job_id is not None:
                    await update_transfer_status(db, job_id, "pending")
                else:
                    await create_transfer(
                        db,
                        self.job_id,
                        config.source_chat_id,
                        config.target_chat_id,
                        config.mode.value,
                        config.target_type.value,
                        config.model_dump(mode="json"),
                        owner_user_id=owner_user_id,
                    )
            finally:
                await db.close()

        self._task = asyncio.create_task(self._run())
        return self.job_id

    def pause(self) -> None:
        if self.status == TransferStatus.running:
            self._pause_event.clear()
            self.status = TransferStatus.paused

    def resume(self) -> None:
        if self.status == TransferStatus.paused:
            self._pause_event.set()
            self.status = TransferStatus.running

    def cancel(self) -> None:
        """Stop the job now.

        Waits (rate limiting, cooldowns, FloodWait, pause, message collection,
        the queue for a job slot) are interrupted. A message that is being
        sent is allowed to finish, except that a file download or upload in
        progress is aborted; the job then ends before the next message.
        """
        self._cancelled = True
        self._cancel_event.set()
        self._pause_event.set()  # unblock if paused
        self.status = TransferStatus.cancelled
        # A task that has not taken its first step yet would be cancelled without
        # ever running its cleanup; _run() notices the flag instead.
        if self.is_running and self._started and not self._in_transfer:
            self._task.cancel()

    async def stop(self) -> None:
        """Cancel the job and wait until it has ended and written its last record."""
        self.cancel()
        await self.wait()

    async def interrupt(self) -> None:
        """End the job without a verdict: the process is stopping, and the next one offers to continue it."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await self.wait()

    async def _sleep(self, seconds: float) -> None:
        """Sleep that returns early when the job is cancelled."""
        try:
            await asyncio.wait_for(self._cancel_event.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _wait_while_paused(self, db) -> None:
        """Hold the job while it is paused. Returns at once when it is not."""
        if self._pause_event.is_set():
            return
        await self._broadcast("job_paused", {})
        if self._persist_checkpoints:
            await update_transfer_status(
                db,
                self.job_id,
                "paused",
                transferred_count=self.progress.transferred_count,
                failed_count=self.progress.failed_count,
            )
        await self._wait_for_resume()
        self._forget_window()
        if self._cancelled:
            return
        self.status = TransferStatus.running
        await self._broadcast("job_resumed", {})

    async def _wait_for_daily_window(self, needed: int) -> None:
        """Wait until the daily cap has room for *needed* messages (or the job is cancelled).

        The wait can last a day, so the job's slot is free for others meanwhile.
        """
        self._give_slot()
        while not self._cancelled and self.rate_limiter.check_daily_cap(needed):
            wait = self.rate_limiter.seconds_until_daily_room(needed)
            if self.progress.daily_cap_resume_at is None:
                resume_at = datetime.fromtimestamp(time.time() + wait, UTC).isoformat(timespec="seconds")
                self.progress.daily_cap_resume_at = resume_at
                await self._broadcast("daily_cap", {"remaining": 0, "resume_at": resume_at})
            await self._sleep(wait)
        self.progress.daily_cap_resume_at = None
        self._forget_window()
        if not self._cancelled:
            await self._take_slot()

    # ── Core transfer loop ────────────────────────────

    async def _run(self) -> None:
        self._started = True
        try:
            if self._cancelled:
                raise asyncio.CancelledError  # cancelled before the first step
            await self._take_slot()
            await self._run_inner()
        except asyncio.CancelledError:
            if not self._cancelled:
                raise  # not ours: the server is shutting down
            # Cancelled by the user while still queued for a job slot.
            db = await get_db() if self._persist_checkpoints else None
            try:
                await self._finish(db, "cancelled")
            finally:
                if db:
                    await db.close()
        except Exception:
            # Outside what _run_inner() handles: the database, most likely. Without
            # this the job would look as if it were running forever.
            logger.exception("Job %s ended with an unexpected error", self.job_id)
            self.crashed = True
            self.status = TransferStatus.failed
            self.progress.last_error = "Unexpected error"
            await self._broadcast("job_failed", self._summary())
        finally:
            self._give_slot()

    # ── Job slots ─────────────────────────────────────
    #
    # A hosted instance runs a limited number of jobs at once (the semaphore
    # shared by all engines). A job holds a slot while it works and gives it
    # back for waits that can last hours: a pause, the daily cap. Otherwise a
    # few waiting jobs would keep every other user's job in the queue.

    async def _take_slot(self) -> None:
        """Wait for a job slot. Returns without one if the job is cancelled first."""
        if self._semaphore is None or self._has_slot:
            return
        acquire = asyncio.ensure_future(self._semaphore.acquire())
        cancelled = asyncio.ensure_future(self._cancel_event.wait())
        try:
            await asyncio.wait({acquire, cancelled}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cancelled.cancel()
            if acquire.done() and not acquire.cancelled() and acquire.exception() is None:
                self._has_slot = True
            else:
                acquire.cancel()

    def _give_slot(self) -> None:
        if self._semaphore is not None and self._has_slot:
            self._has_slot = False
            self._semaphore.release()

    async def _wait_for_resume(self) -> None:
        """Wait out a pause without a job slot, and take one again to go on.

        Returns holding a slot and not paused, or cancelled. The job can be
        paused again while it queues for the slot; it then gives the slot
        back and waits once more.
        """
        self._give_slot()
        while not self._cancelled:
            await self._pause_event.wait()
            if self._cancelled:
                break
            await self._take_slot()
            if self._pause_event.is_set():
                break
            self._give_slot()

    async def _finish(self, db, final: str) -> None:
        """Record and announce how the job ended."""
        self.status = TransferStatus(final)
        if self._persist_checkpoints and db:
            await update_transfer_status(
                db,
                self.job_id,
                final,
                transferred_count=self.progress.transferred_count,
                failed_count=self.progress.failed_count,
                skipped_count=self.progress.skipped_count,
            )
        await self._broadcast(f"job_{final}", self._summary())

    async def _run_inner(self) -> None:
        self.status = TransferStatus.running
        start_time = time.time()

        db = None
        if self._persist_checkpoints:
            db = await get_db()

        try:
            cfg = self.config
            source_account = cfg.source_account
            target_account = opposite_account(source_account)
            source_client = self._session_manager.get_client(source_account)
            dest_client = self._session_manager.get_client(target_account)
            self._clients = (source_client, dest_client)
            await self._restore_connection()

            # Resolve target entity (must be resolved by dest_client)
            dest_entity = None  # a new chat is looked up or created further down
            if cfg.target_type == TargetType.saved_messages:
                dest_entity = await dest_client.get_me()
            elif cfg.target_type == TargetType.manual:
                dest_entity = await resolve_chat(dest_client, cfg.target_chat_id)

            self._source_entity_a = await resolve_chat(source_client, cfg.source_chat_id)
            if has_shared_message_ids(self._source_entity_a):
                try:
                    self._source_entity_b = await resolve_chat(dest_client, cfg.source_chat_id)
                except (ChatNotFoundError, tg_errors.RPCError):
                    logger.info("The destination account cannot see the source chat")

            # Forwarding directly needs the destination account to see the source
            # chat, and to know its messages by the same ids. Otherwise the source
            # account can forward to a relay group both accounts are in.
            if self._effective_mode == "forward" and self._source_entity_b is None:
                self._effective_mode = "relay_forward" if await self._use_relay_group() else "copy"

            self.progress.mode = self._effective_mode

            # Ids already transferred along this route (these two Telegram
            # accounts, this source chat, this destination), by this job or an
            # earlier one: a re-run after a restart gets a new job id.
            if self._persist_checkpoints:
                source_id = await self._session_manager.get_account_id(source_account)
                dest_id = await self._session_manager.get_account_id(target_account)
                if self._owner_user_id is None:
                    await adopt_unrouted_transfers(db, source_account, source_id, dest_id)
                await set_transfer_route(db, self.job_id, source_id, dest_id)
                dest_chat_id = cfg.target_chat_id
                if cfg.target_type == TargetType.new_chat:
                    dest_chat_id = await get_created_chat(
                        db, source_id, cfg.source_chat_id, dest_id, self._owner_user_id
                    )
                    dest_entity = await self._created_chat(dest_client, dest_chat_id)
                    if dest_entity is None:
                        dest_chat_id = None
                    else:
                        await set_transfer_destination(db, self.job_id, dest_chat_id)
                self._route = _Route(
                    source_id,
                    cfg.source_chat_id,
                    dest_id,
                    cfg.target_type.value,
                    dest_chat_id,
                    self._owner_user_id,
                )
                processed = await get_processed_msg_ids(db, self.job_id)
                processed |= await get_done_msg_ids_for_route(db, *self._route)
                # The daily count is kept in memory; after a restart the records are
                # what remembers how much of today's allowance is used.
                sent_at = await get_recent_sends(db, self._owner_user_id, datetime.now(UTC) - timedelta(days=1))
                self.rate_limiter.restore_daily([moment.timestamp() for moment in sent_at])
            else:
                processed = set()

            # Both this read and copy mode's later range reads are plain
            # newest-to-oldest history reads. An earlier version of this file noted
            # that reverse=True hung on some chat types and that fetching by id
            # right after a fast collection was throttled. Neither was measured
            # again, so neither is relied on.
            logger.info("Reading the source chat to plan the transfer...")
            plan = await self._collect_plan(source_client, cfg, processed)
            if self._persist_checkpoints:
                await update_transfer_status(db, self.job_id, "running", total_messages=self.progress.total_messages)
            await self._broadcast("progress", self.progress.model_dump())
            logger.info("Planned %d messages, starting transfer", len(plan))

            # Only now: a chat with nothing to transfer leaves no empty group behind.
            if dest_entity is None and len(plan):
                dest_entity = await self._create_chat(db, dest_client)

            size_limit = (cfg.max_file_size_mb or 0) * 1024 * 1024

            for unit in plan.units():
                # Check cancellation
                if self._cancelled:
                    break

                await self._wait_while_paused(db)
                if self._cancelled:
                    break

                # File size filter (copy mode only — forward doesn't re-upload). Checked
                # per message, not in the plan: a job can fall back to copy part-way.
                if self._effective_mode == "copy" and size_limit:
                    small_enough = [item for item in unit if item.file_size <= size_limit]
                    self.progress.skipped_count += len(unit) - len(small_enough)
                    unit = small_enough
                    if not unit:
                        continue

                # At the daily cap the job waits for the next window by itself. A pause
                # requested during that wait still holds once the window reopens.
                if self.rate_limiter.check_daily_cap(len(unit)):
                    await self._wait_for_daily_window(len(unit))
                    await self._wait_while_paused(db)
                    if self._cancelled:
                        break

                # Rate limit (use effective mode, not config mode). An album waits as
                # long as its messages would one by one.
                for item in unit:
                    op = self._get_op_type(item.has_file)
                    logger.debug("Acquiring rate limit for msg #%d (op=%s)", item.id, op)
                    await asyncio.wait_for(self.rate_limiter.acquire(op), timeout=30.0)

                if self._cancelled:
                    break

                if not await self._transfer_unit(db, source_client, dest_client, dest_entity, plan, unit):
                    break  # cancelled

                # Update progress
                self.progress.current_message_id = unit[-1].id
                self.progress.elapsed_seconds = time.time() - start_time
                done = self.progress.transferred_count + self.progress.failed_count + self.progress.skipped_count
                total = self.progress.total_messages
                if total > 0:
                    self.progress.percent = min(done / total * 100, 100.0)

                if self.progress.transferred_count > 0 and self.progress.elapsed_seconds > 0 and total > done:
                    rate = self.progress.transferred_count / self.progress.elapsed_seconds
                    remaining = total - done
                    self.progress.estimated_remaining_seconds = remaining / rate if rate > 0 else None
                else:
                    self.progress.estimated_remaining_seconds = None

                await self._broadcast("progress", self.progress.model_dump())

                if self._cancelled:
                    break

                # Batch cooldown
                batches_before = self.rate_limiter.batches_sent
                for _ in unit:
                    await self.rate_limiter.batch_cooldown()

                # Relay cleanup during batch cooldown
                if self.rate_limiter.batches_sent != batches_before and self._pending_relay_ids:
                    await self._session_manager.cleanup_relay_messages(self._pending_relay_ids)
                    self._pending_relay_ids.clear()

                # Try to recover rate
                self.rate_limiter.try_recover_rate()

            self.progress.elapsed_seconds = time.time() - start_time
            await self._finish(db, "cancelled" if self._cancelled else "completed")

        except asyncio.CancelledError:
            if not self._cancelled:
                raise  # not ours: the server is shutting down
            await self._finish(db, "cancelled")
        except Exception as e:
            logger.exception("Transfer failed")
            _strategy, reason = classify(e)
            self.progress.last_error = reason
            self.account_error = isinstance(e, ACCOUNT_ERRORS)
            self.crashed = isinstance(e, sqlite3.Error)  # what is sent cannot be recorded
            await self._finish(db, "failed")
        finally:
            # Final relay cleanup
            if self._pending_relay_ids and self._session_manager:
                try:
                    await self._session_manager.cleanup_relay_messages(self._pending_relay_ids)
                except Exception:
                    logger.warning("Relay cleanup failed during transfer finalization", exc_info=True)
                finally:
                    self._pending_relay_ids.clear()
            if db:
                try:
                    await db.commit()
                except Exception:
                    logger.error("Final db.commit() failed — message records may be lost", exc_info=True)
                await db.close()

    # ── Destination made for the job ──────────────────

    @staticmethod
    async def _created_chat(dest_client, chat_id: int | None):
        """The chat an earlier job created, or None if there is none or the account is no longer in it."""
        if chat_id is None:
            return None
        try:
            entity = await resolve_chat(dest_client, chat_id)
        except (ChatNotFoundError, tg_errors.ChannelPrivateError, tg_errors.ChannelInvalidError):
            logger.info("The chat created by an earlier transfer is gone")
            return None
        return None if getattr(entity, "left", False) else entity

    async def _create_chat(self, db, dest_client):
        """Create a private chat in the destination account that matches the source chat.

        A channel becomes a channel. Everything else becomes a supergroup:
        unlike a basic group it has no size limit and can hold a long history.
        """
        source = self._source_entity_a
        broadcast = isinstance(source, types.Channel) and bool(source.broadcast)
        title = "Saved Messages" if getattr(source, "is_self", False) else utils.get_display_name(source)
        request = functions.channels.CreateChannelRequest(
            title=(title or "Telegram chat")[:_TITLE_LIMIT], about="", broadcast=broadcast, megagroup=not broadcast
        )
        asked_at = datetime.now(UTC)
        unanswered = 0  # requests that ended without saying whether the chat was created
        while True:
            # Like a message being sent: a cancel waits until the new chat is on
            # record, or the next job would create another one.
            self._in_transfer = True
            try:
                chat = (
                    await self._find_unrecorded_chat(db, dest_client, request.title, asked_at) if unanswered else None
                )
                if chat is None:
                    chat = (await dest_client(request)).chats[0]
                if self._persist_checkpoints:
                    chat_id = utils.get_peer_id(chat)
                    await set_transfer_destination(db, self.job_id, chat_id)
                    self._route = self._route._replace(dest_chat_id=chat_id)
                return chat
            except tg_errors.FloodWaitError as exc:
                flood = exc
            except (OSError, tg_errors.RPCError) as exc:
                if classify(exc)[0] != Strategy.retry:
                    raise
                flood = None
                if not await self._restore_connection():
                    unanswered += 1
                    if unanswered == _MAX_ATTEMPTS:
                        raise
                    await self._sleep(2**unanswered)
                unanswered = max(unanswered, 1)
            finally:
                self._in_transfer = False
            if flood is not None:
                # Telegram limits how many chats an account may create; the wait can be hours.
                self._give_slot()
                await self._wait_out_flood(flood)
                await self._take_slot()
            if self._cancelled:
                raise asyncio.CancelledError

    async def _find_unrecorded_chat(self, db, dest_client, title: str, since: datetime):
        """The chat that a request without an answer created after all, or None."""
        since -= timedelta(minutes=5)  # this server's clock may differ from Telegram's
        async for dialog in dest_client.iter_dialogs(limit=_RECENT_CHATS):
            chat = dialog.entity
            if not isinstance(chat, types.Channel) or not chat.creator or chat.title != title or chat.date < since:
                continue
            # Another chat of the same name may have got its own just before.
            if db is None or not await is_transfer_destination(db, utils.get_peer_id(chat)):
                return chat
        return None

    async def _use_relay_group(self) -> bool:
        """Get the relay group, creating it if needed. False if there is none to be had (now)."""
        if self._relay_source is not None:
            return True
        if self._no_relay_group:
            return False
        while True:
            try:
                relay_a, relay_b = await self._session_manager.ensure_relay_group()
                break
            except Exception as exc:
                if isinstance(exc, OSError) and await self._restore_connection():
                    continue
                logger.warning("Relay group unavailable", exc_info=True)
                # A copy job needs the group for every file. It asks again only if
                # the reason may pass.
                self._no_relay_group = classify(exc)[0] == Strategy.fail
                return False
        # Access hashes differ per account: each side must use its own view.
        a_sends = self.config.source_account == "account_a"
        self._relay_source, self._relay_dest = (relay_a, relay_b) if a_sends else (relay_b, relay_a)
        logger.info("Using relay group %s", self._session_manager.relay_group_id)
        return True

    async def _restore_connection(self) -> bool:
        """If the connection to Telegram is down, wait until it is back (or the job is cancelled).

        Telethon reconnects by itself a few times and then gives up; every
        request after that fails at once. A job that runs for days has to
        outlast an outage longer than that.

        Returns False if no connection was down: the error had another cause.

        Raises:
            CancelledError: The job was cancelled before the connection was back.
        """
        down = [client for client in self._clients if not client.is_connected()]
        if not down:
            return False
        logger.warning("Connection to Telegram lost, waiting for it")
        self.progress.is_reconnecting = True
        await self._broadcast("progress", self.progress.model_dump())
        if time.monotonic() - self._restored_at > _STABLE_AFTER:
            self._reconnect_delay = _RECONNECT_DELAY
        else:
            await self._sleep_before_reconnect()
        for client in down:
            while not self._cancelled and not client.is_connected():
                try:
                    await connect(client)
                except (OSError, tg_errors.RPCError) as exc:
                    if classify(exc)[0] == Strategy.fail:
                        raise  # logged out, for example: trying again does not help
                    logger.info(
                        "Still no connection to Telegram (%s), next attempt in %d s", exc, self._reconnect_delay
                    )
                    await self._sleep_before_reconnect()
        self.progress.is_reconnecting = False
        if self._cancelled:
            raise asyncio.CancelledError
        self._restored_at = time.monotonic()
        self._forget_window()
        await self._broadcast("progress", self.progress.model_dump())
        return True

    async def _sleep_before_reconnect(self) -> None:
        await self._sleep(self._reconnect_delay)
        self._reconnect_delay = min(self._reconnect_delay * 2, _RECONNECT_DELAY_MAX)

    async def _wait_out_flood(self, exc: tg_errors.FloodError) -> None:
        """Tell subscribers about a FloodWait and sleep through it (wakes on cancel)."""
        self.progress.is_rate_limited = True
        self.progress.rate_limit_wait_seconds = exc.seconds
        await self._broadcast("rate_limited", {"wait_seconds": exc.seconds})
        await self._sleep(exc.seconds * get_settings().flood_extra_buffer)
        self.progress.is_rate_limited = False
        self.progress.rate_limit_wait_seconds = None

    async def _collect_plan(self, source_client, cfg: TransferJobCreate, processed: set[int]) -> _Plan:
        """Read the source chat once and decide which messages this job transfers.

        Reads newest to oldest (Telegram's own order) and keeps only what the
        loop needs per message; the Telethon objects are not kept. Every
        filter that depends on the message alone is applied here, so the
        total is exact before the first message is sent.

        If the job has a message limit and the chat holds more, the oldest
        messages are kept and the shortfall is recorded on ``progress``, so
        the result says what was left instead of looking complete.
        """
        date_from = _as_utc(cfg.date_from)
        date_to = _as_utc(cfg.date_to)
        whitelist = _keywords(cfg.keyword_whitelist)
        blacklist = _keywords(cfg.keyword_blacklist)

        plan = _Plan()
        skipped = 0
        already_transferred = 0
        # offset_date is an exclusive upper bound; one day later covers date_to's whole day.
        read_kwargs: dict = {"offset_date": date_to + timedelta(days=1)} if date_to else {}
        last_id = 0
        finished = False
        while not finished:
            try:
                # After an interruption, continue below the last message that was read.
                kwargs = {"offset_id": last_id} if last_id else read_kwargs
                async for msg in source_client.iter_messages(self._source_entity_a, **kwargs):
                    last_id = msg.id
                    if msg.action:
                        continue  # service message ("X joined the group")
                    if date_from and msg.date and msg.date < date_from:
                        break  # older than the range: nothing further back is wanted
                    if date_to and msg.date and msg.date > date_to:
                        continue
                    if msg.id in processed:
                        already_transferred += 1
                        skipped += 1
                        continue
                    if not self._wanted(msg, cfg, whitelist, blacklist):
                        skipped += 1
                        continue
                    is_preview = isinstance(msg.media, types.MessageMediaWebPage)
                    file = None if is_preview else msg.file
                    plan.add(msg.id, file is not None, (file.size or 0) if file else 0, msg.date, msg.grouped_id)
                finished = True
            except tg_errors.FloodWaitError as exc:
                await self._wait_out_flood(exc)
            except OSError:
                if not await self._restore_connection():
                    raise

        plan.reverse()  # oldest first, so the destination ends up in chronological order

        if self._max_messages is not None and len(plan) > self._max_messages:
            first_left = plan.date_of(self._max_messages)
            self.progress.remaining_count = len(plan) - self._max_messages
            self.progress.remaining_from = first_left.date().isoformat() if first_left else None
            plan.truncate(self._max_messages)
            logger.warning(
                "Job limit of %d messages reached; %d newer messages are left for another job",
                self._max_messages,
                self.progress.remaining_count,
            )

        self.progress.skipped_count = skipped
        self.progress.already_transferred_count = already_transferred
        self.progress.total_messages = len(plan) + skipped
        return plan

    @staticmethod
    def _wanted(msg, cfg: TransferJobCreate, whitelist: list[str], blacklist: list[str]) -> bool:
        """Content filters that depend on the message alone."""
        text = msg.message or ""
        has_media = msg.media is not None
        if has_media and not text and not cfg.include_media:
            return False
        if text and not has_media and not cfg.include_text:
            return False
        text_lower = text.lower()
        if whitelist and text_lower and not any(k in text_lower for k in whitelist):
            return False
        if blacklist and text_lower and any(k in text_lower for k in blacklist):
            return False
        return True

    async def _message_for_copy(self, source_client, plan: _Plan, index: int):
        """The message object for ``plan[index]``, or None if it no longer exists.

        Copying needs the message itself. It is read again, together with the
        next planned messages, as one id range: the same kind of history read
        the plan was built from, spread over the job instead of held in memory.
        """
        msg_id = plan.ids[index]
        if msg_id not in self._window_ids:
            wanted = plan.ids[index : index + _COPY_WINDOW]
            found = await self._read_source(source_client, wanted[0], wanted[-1])
            self._window_ids = set(wanted)
            self._window = {found_id: msg for found_id, msg in found.items() if found_id in self._window_ids}
        return self._window.get(msg_id)

    def _forget_window(self) -> None:
        """Read messages again before copying them: a file reference in them expires after a while."""
        self._window = {}
        self._window_ids = set()

    async def _read_source(self, source_client, first_id: int, last_id: int) -> dict[int, object]:
        """Messages of the source chat by id, waiting out a FloodWait or lost connection."""
        while True:
            try:
                return await self._read_range(source_client, self._source_entity_a, first_id, last_id)
            except tg_errors.FloodWaitError as exc:
                await self._wait_out_flood(exc)
                if self._cancelled:
                    raise asyncio.CancelledError
            except OSError:
                if not await self._restore_connection():
                    raise

    @staticmethod
    async def _read_range(client, chat, first_id: int, last_id: int) -> dict[int, object]:
        """Messages with ids from *first_id* to *last_id*, both included."""
        # min_id and max_id are exclusive bounds.
        return {msg.id: msg async for msg in client.iter_messages(chat, min_id=first_id - 1, max_id=last_id + 1)}

    async def _transfer_unit(
        self, db, source_client, dest_client, dest_entity, plan: _Plan, unit: list[_Planned]
    ) -> bool:
        """Transfer one message, or one album, in the current mode and make the outcome durable.

        Returns False if the job was cancelled before there was an outcome.
        """
        while True:
            msgs = None
            if self._effective_mode == "copy":
                msgs, present = [], []
                for item in unit:
                    msg = await self._message_for_copy(source_client, plan, item.index)
                    if msg is None:
                        await self._settle(db, item.id, _SKIPPED, reason="Message no longer exists")
                    else:
                        msgs.append(msg)
                        present.append(item)
                unit = present
                if not unit:
                    return True

            ids = [item.id for item in unit]
            self._in_transfer = True
            try:
                logger.debug("Transferring msgs %s (mode=%s)", ids, self._effective_mode)
                result = await self._send_unit(db, source_client, dest_client, dest_entity, ids, msgs)
            finally:
                self._in_transfer = False

            if result == _SPLIT:
                for item in unit:
                    if not await self._transfer_unit(db, source_client, dest_client, dest_entity, plan, [item]):
                        return False
                return True
            if result != _TRY_AGAIN:
                return result == _SETTLED

    async def _settle(
        self, db, msg_id: int, status: str, *, new_id: int | None = None, reason: str | None = None
    ) -> None:
        """Count one message's outcome, announce it, and make it durable.

        Durable before anything else can interrupt: a message that was sent
        must never be sent again.
        """
        if self._persist_checkpoints and db:
            await record_message(db, self.job_id, msg_id, status, dest_msg_id=new_id, error=reason)
            await db.commit()
        if status == _DONE:
            self.progress.transferred_count += 1
            self.rate_limiter.increment_daily()
            await self._broadcast("message_transferred", {"message_id": msg_id})
        elif status == _SKIPPED:
            self.progress.skipped_count += 1
            await self._broadcast("message_skipped", {"message_id": msg_id, "reason": reason})
        else:
            self.progress.failed_count += 1
            await self._broadcast("message_failed", {"message_id": msg_id, "error": reason})

    async def _send_unit(self, db, source_client, dest_client, dest_entity, ids: list[int], msgs: list | None) -> str:
        """Send one message or album, recovering from errors by strategy.

        Forwarding works from the ids alone; *msgs* are the message objects
        and are only needed (and only given) in copy mode.
        """
        mode = self._effective_mode
        attempt = 0  # failed attempts that count against _MAX_ATTEMPTS; waiting out a FloodWait is not one
        reply_to = await self._reply_target(db, msgs[0]) if msgs else None
        while True:
            try:
                if mode == "forward":
                    sent = _new_ids(
                        ids, await dest_client.forward_messages(dest_entity, _one_or_many(ids), self._source_entity_b)
                    )
                elif mode == "relay_forward":
                    relayed = await self._send_to_relay(source_client, ids)
                    relay_ids = list(relayed.values())
                    arrived = _new_ids(
                        relay_ids,
                        await dest_client.forward_messages(dest_entity, _one_or_many(relay_ids), self._relay_dest),
                    )
                    sent = {msg_id: arrived[relay_id] for msg_id, relay_id in relayed.items() if relay_id in arrived}
                else:
                    sent = await self._copy(source_client, dest_client, dest_entity, msgs, reply_to)

                for msg_id in ids:
                    if msg_id in sent:
                        await self._settle(db, msg_id, _DONE, new_id=sent[msg_id])
                    else:
                        await self._settle(db, msg_id, _SKIPPED, reason=_GONE)
                return _SETTLED

            except _TransferCancelled:
                return _CANCELLED

            except Exception as exc:
                if mode == "relay_forward" and isinstance(exc, tg_errors.ChatForwardsRestrictedError):
                    logger.warning("Source chat forbids forwarding, downgrading to copy mode")
                    self._copy_by_reference = False
                    self._effective_mode = self.progress.mode = "copy"
                    return _TRY_AGAIN
                if mode == "forward" and isinstance(exc, tg_errors.MessageIdInvalidError):
                    # Either the message is gone, or the destination account joined later
                    # and the chat hides its earlier history. The source account can tell.
                    if await self._use_relay_group():
                        self._effective_mode = self.progress.mode = "relay_forward"
                        return _TRY_AGAIN
                if mode == "relay_forward" and isinstance(exc, tg_errors.MessageIdInvalidError):
                    if self._source_entity_b is not None:  # it is gone, not hidden: forward the rest directly
                        self._effective_mode = self.progress.mode = "forward"
                if reply_to is not None and _is_missing_reply_target(exc):
                    reply_to = None  # the copy it replied to was deleted; send it without the reply
                    continue

                outdated = isinstance(exc, _REFERENCE_ERRORS)
                if isinstance(exc, OSError):
                    outdated = await self._restore_connection()  # an outage can last longer than a reference
                if msgs and outdated:
                    found = await self._read_source(source_client, ids[0], ids[-1])
                    msgs = [found.get(msg.id, msg) for msg in msgs]

                strategy, reason = classify(exc)
                logger.warning("msgs %s attempt %d: %s → %s", ids, attempt + 1, reason, strategy)

                if strategy == Strategy.fail:
                    if isinstance(exc, LOGIN_ERRORS):
                        await self._broadcast("auth_expired", {"reason": reason})
                    raise  # propagate to _run_inner()

                if strategy == Strategy.skip:
                    if len(ids) > 1:
                        return _SPLIT  # find out which of them it is
                    await self._settle(db, ids[0], _SKIPPED, reason=reason)
                    return _SETTLED

                if strategy == Strategy.pause:
                    await self._wait_out_flood(exc)
                    if self._cancelled:
                        return _CANCELLED
                    # Slow mode and upload limits are not a sign of sending too fast.
                    if isinstance(exc, tg_errors.FloodWaitError):
                        self.rate_limiter.record_flood_wait()

                        if self.rate_limiter.should_auto_pause():
                            self.progress.last_error = "Auto-paused: too many FloodWaits"
                            await self._broadcast("auto_paused", {"reason": "flood_limit"})
                            self.pause()
                            await self._wait_for_resume()
                            if self._cancelled:
                                return _CANCELLED
                    continue  # try again after the wait

                # Strategy.retry — exponential backoff
                attempt += 1
                if attempt >= _MAX_ATTEMPTS:
                    for msg_id in ids:
                        await self._settle(db, msg_id, _FAILED, reason=reason)
                    return _SETTLED
                await self._sleep(2 ** (attempt - 1))
                if self._cancelled:
                    return _CANCELLED

    async def _send_to_relay(self, source_client, ids: list[int]) -> dict[int, int]:
        """Forward messages to the relay group; returns each one's id there.

        Raises:
            MessageIdInvalidError: None of the messages exists any more.
        """
        forwarded = await source_client.forward_messages(self._relay_source, _one_or_many(ids), self._source_entity_a)
        relayed = _new_ids(ids, forwarded)
        self._pending_relay_ids.extend(relayed.values())
        return relayed

    # ── Copy mode ─────────────────────────────────────

    async def _reply_target(self, db, msg) -> int | None:
        """The copy of the message that *msg* replies to, if this route has transferred it."""
        header = msg.reply_to
        if self._route is None or not isinstance(header, types.MessageReplyHeader):
            return None
        if header.reply_to_peer_id is not None or not header.reply_to_msg_id:
            return None  # a reply to a message in another chat
        return await get_dest_msg_id_for_route(db, *self._route, source_msg_id=header.reply_to_msg_id)

    async def _copy(self, source_client, dest_client, dest_entity, msgs: list, reply_to: int | None) -> dict[int, int]:
        """Re-create messages as the destination account; returns the new id of each."""
        origin = await self._origin_of(source_client, msgs[0])
        if self._copy_by_reference and any(is_file(msg) for msg in msgs):
            try:
                files = await self._files_for_destination(source_client, dest_client, msgs)
                if files is not None:
                    return await copy_messages(
                        dest_client, dest_entity, msgs, files=files, reply_to=reply_to, origin=origin
                    )
            except tg_errors.ChatForwardsRestrictedError:
                logger.info("The source chat protects its content: files are downloaded and uploaded")
                self._copy_by_reference = False
            except (
                tg_errors.MediaEmptyError,
                tg_errors.MediaInvalidError,
                tg_errors.GroupedMediaInvalidError,
                tg_errors.MessageIdInvalidError,
                *_REFERENCE_ERRORS,
            ) as exc:
                logger.info("Files of msgs %s cannot be sent by reference (%s)", [m.id for m in msgs], exc)
        return await copy_messages(
            dest_client,
            dest_entity,
            msgs,
            reply_to=reply_to,
            origin=origin,
            progress_cb=self._make_progress_cb,
            upload_limit=self._UPLOAD_LIMIT,
        )

    async def _origin_of(self, source_client, msg) -> str | None:
        """Who wrote a message and when, if copies are to say so: "Ada Lovelace · 2024-03-05 14:20"."""
        if not self.config.show_origin:
            return None
        written = _as_utc(msg.date).astimezone(ZoneInfo(self.config.timezone)).strftime("%Y-%m-%d %H:%M")
        name = await self._author_of(source_client, msg)
        return f"{name} · {written}" if name else written

    async def _author_of(self, source_client, msg) -> str:
        """The writer's name; for a channel's own posts their signature, if any."""
        if msg.post:
            return msg.post_author or ""
        if msg.sender is not None:
            return utils.get_display_name(msg.sender)
        if msg.sender_id is None:
            return ""
        # Not among the people that came with the messages: ask once per writer.
        if msg.sender_id not in self._author_names:
            try:
                writer = await source_client.get_entity(msg.sender_id)
            except (ValueError, tg_errors.BadRequestError):  # unknown to this account
                writer = None
            self._author_names[msg.sender_id] = utils.get_display_name(writer) if writer else ""
        return self._author_names[msg.sender_id]

    async def _files_for_destination(self, source_client, dest_client, msgs: list) -> list | None:
        """The messages' files, as the destination account may send them.

        A file can be sent again without uploading it, but only with a
        reference obtained by the account that sends it: from the source chat
        if that account sees the messages there, else from the relay group.
        None if neither works.
        """
        ids = [msg.id for msg in msgs]
        if self._source_entity_b is not None:
            seen = await self._read_range(dest_client, self._source_entity_b, ids[0], ids[-1])
            if all(msg_id in seen and is_file(seen[msg_id]) for msg_id in ids):
                return [seen[msg_id].media for msg_id in ids]
        if not await self._use_relay_group():
            return None
        relayed = await self._send_to_relay(source_client, ids)
        if len(relayed) != len(ids):
            return None
        seen = await self._read_range(dest_client, self._relay_dest, min(relayed.values()), max(relayed.values()))
        if not all(relay_id in seen and is_file(seen[relay_id]) for relay_id in relayed.values()):
            return None
        return [seen[relayed[msg_id]].media for msg_id in ids]

    def _make_progress_cb(self, msg_id: int, phase: str, total_bytes: int):
        """Create a Telethon progress_callback that broadcasts download/upload %."""
        last_pct = [-1]  # mutable for closure

        def callback(current, total):
            if self._cancelled:
                raise _TransferCancelled
            t = total or total_bytes
            pct = int(current / t * 100) if t else 0
            # Only broadcast every 10% to avoid flooding SSE
            bucket = pct // 10 * 10
            if bucket != last_pct[0]:
                last_pct[0] = bucket
                size_mb = round(t / (1024 * 1024), 1)
                self._broadcast_sync(
                    "file_progress",
                    {
                        "message_id": msg_id,
                        "phase": phase,
                        "percent": pct,
                        "size_mb": size_mb,
                    },
                )

        return callback

    _UPLOAD_LIMIT = 2 * 1024 * 1024 * 1024  # 2GB — Telegram non-Premium upload limit

    def _get_op_type(self, has_file: bool) -> str:
        if self._effective_mode == "forward":
            return "forward"
        if self._effective_mode == "relay_forward":
            return "relay_forward"
        return "copy_file" if has_file else "copy_text"
