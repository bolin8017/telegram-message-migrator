import asyncio
import logging
import time
import uuid
from array import array
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from telethon import errors as tg_errors
from telethon.tl import types

from .config import get_settings
from .database import (
    adopt_unrouted_transfers,
    create_transfer,
    get_db,
    get_done_msg_ids_for_route,
    get_processed_msg_ids,
    get_recent_sends,
    record_message,
    set_transfer_route,
    update_transfer_status,
)
from .error_strategies import Strategy, classify
from .event_broadcaster import EventBroadcaster
from .message_copy import copy_message
from .models import TransferJobCreate, TransferProgress, TransferStatus
from .rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


# Return values for _transfer_message
_DONE = "done"
_SKIPPED = "skipped"
_FAILED = "failed"
_CANCELLED = "cancelled"  # the job was cancelled while this message was in hand; nothing is recorded
_RETRY_AS_COPY = "retry_as_copy"  # the source forbids forwarding; the job has switched to copy mode

# Copy mode reads message objects again in id ranges of this many planned
# messages, so at most this many are in memory at a time.
_COPY_WINDOW = 200


class _Planned(NamedTuple):
    """One message the job will transfer."""

    id: int
    has_file: bool  # carries a file (decides the rate-limit bucket in copy mode)
    file_size: int  # bytes; 0 when there is no file


class _Plan:
    """The ids of the messages to transfer, oldest first, with what the loop needs per message.

    Held in arrays (about 25 bytes per message) instead of Telethon objects
    (kilobytes each): a plan for a million messages fits in tens of megabytes.
    """

    def __init__(self) -> None:
        self.ids = array("q")
        self._sizes = array("q")
        self._dates = array("q")  # unix seconds, 0 if unknown
        self._has_file = bytearray()

    def add(self, msg_id: int, has_file: bool, file_size: int, date: datetime | None) -> None:
        self.ids.append(msg_id)
        self._has_file.append(1 if has_file else 0)
        self._sizes.append(file_size)
        self._dates.append(int(date.timestamp()) if date else 0)

    def reverse(self) -> None:
        for column in (self.ids, self._sizes, self._dates, self._has_file):
            column.reverse()

    def truncate(self, length: int) -> None:
        for column in (self.ids, self._sizes, self._dates, self._has_file):
            del column[length:]

    def date_of(self, index: int) -> datetime | None:
        seconds = self._dates[index]
        return datetime.fromtimestamp(seconds, UTC) if seconds else None

    def __len__(self) -> int:
        return len(self.ids)

    def __getitem__(self, index: int) -> _Planned:
        return _Planned(self.ids[index], bool(self._has_file[index]), self._sizes[index])


def _keywords(value: str) -> list[str]:
    return [k.strip().lower() for k in value.split(",") if k.strip()] if value else []


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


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

        self._task: asyncio.Task | None = None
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
        self._relay_a = None
        self._relay_b = None
        self._pending_relay_ids: list[int] = []
        self._source_entity_a = None
        # Copy mode: message objects of the id range currently being copied.
        self._window: dict[int, object] = {}
        self._window_ids: set[int] = set()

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
        """True while the job task exists and has not finished."""
        return self._task is not None and not self._task.done()

    async def start(self, config: TransferJobCreate, owner_user_id: int | None = None) -> str:
        """Start a job. *owner_user_id* is the hosted user it belongs to (None: single-user)."""
        # Guard against concurrent jobs
        if self.is_running:
            raise RuntimeError("A transfer is already in progress")

        self.job_id = uuid.uuid4().hex
        self._owner_user_id = owner_user_id
        self.config = config
        self.status = TransferStatus.pending
        self.progress = TransferProgress()
        self.rate_limiter.reset()
        self._cancelled = False
        self._cancel_event.clear()
        self._in_transfer = False
        self._started = False
        self._window = {}
        self._window_ids = set()
        self._pause_event.set()
        self._effective_mode = config.mode.value

        if self._persist_checkpoints:
            db = await get_db()
            try:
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
        if self._task is not None:
            await asyncio.wait({self._task})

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
        if self._cancelled:
            return
        self.status = TransferStatus.running
        await self._broadcast("job_resumed", {})

    async def _wait_for_daily_window(self) -> None:
        """At the daily cap, wait until the 24-hour window starts over (or the job is cancelled).

        The wait can last a day, so the job's slot is free for others meanwhile.
        """
        self._give_slot()
        while not self._cancelled and self.rate_limiter.check_daily_cap():
            wait = self.rate_limiter.seconds_until_daily_reset()
            if self.progress.daily_cap_resume_at is None:
                resume_at = datetime.fromtimestamp(time.time() + wait, UTC).isoformat(timespec="seconds")
                self.progress.daily_cap_resume_at = resume_at
                await self._broadcast("daily_cap", {"remaining": 0, "resume_at": resume_at})
            await self._sleep(wait)
        self.progress.daily_cap_resume_at = None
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
            from .telegram_client import opposite_account

            source_account = cfg.source_account
            target_account = opposite_account(source_account)
            source_client = self._session_manager.get_client(source_account)
            dest_client = self._session_manager.get_client(target_account)

            # Resolve target entity (must be resolved by dest_client)
            if cfg.target_type.value == "saved_messages":
                dest_entity = await dest_client.get_me()
            else:
                dest_entity = await dest_client.get_entity(cfg.target_chat_id)

            # Resolve source entity for Account B (needed for forward mode)
            # Account B must also be able to see the source chat
            source_entity_b = None

            # If source is a private/user chat, forward mode won't work —
            # Account B can't see Account A's private messages.
            try:
                source_entity_a = await source_client.get_entity(cfg.source_chat_id)
                from telethon.tl.types import User

                is_private = isinstance(source_entity_a, User)
            except Exception:
                is_private = True
                source_entity_a = None

            if is_private and self._effective_mode == "forward":
                # Private chat: Account B can't forward directly, but Account A
                # can forward via relay group (A has access to its own private chats)
                try:
                    self._relay_a, self._relay_b = await self._session_manager.ensure_relay_group()
                    self._effective_mode = "relay_forward"
                    logger.info("Private chat: using relay group for forwarding")
                except Exception:
                    logger.warning("Relay group unavailable for private chat, falling back to copy mode")
                    self._effective_mode = "copy"
            elif self._effective_mode == "forward":
                try:
                    source_entity_b = await dest_client.get_entity(cfg.source_chat_id)
                except Exception:
                    try:
                        self._relay_a, self._relay_b = await self._session_manager.ensure_relay_group()
                        self._effective_mode = "relay_forward"
                        logger.info("Using relay group for forwarding")
                    except Exception:
                        logger.warning("Relay group unavailable, falling back to copy mode")
                        self._effective_mode = "copy"

            # Store source_entity_a for reuse in _transfer_message relay_forward branch
            self._source_entity_a = source_entity_a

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
                processed = await get_processed_msg_ids(db, self.job_id)
                processed |= await get_done_msg_ids_for_route(
                    db,
                    source_id,
                    cfg.source_chat_id,
                    dest_id,
                    cfg.target_type.value,
                    cfg.target_chat_id,
                    owner_user_id=self._owner_user_id,
                )
                # The daily count is kept in memory; after a restart the records are
                # what remembers how much of today's allowance is used.
                sent, first_at = await get_recent_sends(db, self._owner_user_id, datetime.now(UTC) - timedelta(days=1))
                if first_at is not None:
                    self.rate_limiter.restore_daily(sent, first_at.timestamp())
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

            size_limit = (cfg.max_file_size_mb or 0) * 1024 * 1024

            for index in range(len(plan)):
                item = plan[index]

                # Check cancellation
                if self._cancelled:
                    break

                await self._wait_while_paused(db)
                if self._cancelled:
                    break

                # File size filter (copy mode only — forward doesn't re-upload). Checked
                # per message, not in the plan: a job can fall back to copy part-way.
                if self._effective_mode == "copy" and size_limit and item.file_size > size_limit:
                    self.progress.skipped_count += 1
                    continue

                # At the daily cap the job waits for the next window by itself. A pause
                # requested during that wait still holds once the window reopens.
                if self.rate_limiter.check_daily_cap():
                    await self._wait_for_daily_window()
                    await self._wait_while_paused(db)
                    if self._cancelled:
                        break

                # Rate limit (use effective mode, not config mode)
                op = self._get_op_type(item.has_file)
                logger.debug("Acquiring rate limit for msg #%d (op=%s)", item.id, op)
                await asyncio.wait_for(self.rate_limiter.acquire(op), timeout=30.0)

                if self._cancelled:
                    break

                result = await self._transfer_planned(
                    db, source_client, dest_client, dest_entity, source_entity_b, plan, index
                )

                if result == _CANCELLED:
                    break
                if result == _DONE:
                    self.progress.transferred_count += 1
                    self.rate_limiter.increment_daily()
                elif result == _SKIPPED:
                    self.progress.skipped_count += 1
                else:
                    self.progress.failed_count += 1

                # Update progress
                self.progress.current_message_id = item.id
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
                await self.rate_limiter.batch_cooldown()

                # Relay cleanup during batch cooldown
                if self.rate_limiter._batch_counter % get_settings().batch_size == 0:
                    if self._pending_relay_ids:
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

    async def _wait_out_flood(self, exc: tg_errors.FloodWaitError) -> None:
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
                # After a FloodWait, continue below the last message that was read.
                kwargs = {"offset_id": last_id} if last_id else read_kwargs
                async for msg in source_client.iter_messages(cfg.source_chat_id, **kwargs):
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
                    plan.add(msg.id, file is not None, (file.size or 0) if file else 0, msg.date)
                finished = True
            except tg_errors.FloodWaitError as exc:
                await self._wait_out_flood(exc)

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
            self._window_ids = set(wanted)
            while True:
                self._window = {}
                try:
                    # min_id and max_id are exclusive bounds.
                    async for msg in source_client.iter_messages(
                        self.config.source_chat_id, min_id=wanted[0] - 1, max_id=wanted[-1] + 1
                    ):
                        if msg.id in self._window_ids:
                            self._window[msg.id] = msg
                    break
                except tg_errors.FloodWaitError as exc:
                    await self._wait_out_flood(exc)
        return self._window.pop(msg_id, None)

    async def _transfer_planned(
        self, db, source_client, dest_client, dest_entity, source_entity_b, plan: _Plan, index: int
    ) -> str:
        """Transfer ``plan[index]`` in the current mode and make the outcome durable."""
        msg_id = plan.ids[index]
        while True:
            msg = None
            if self._effective_mode == "copy":
                msg = await self._message_for_copy(source_client, plan, index)
                if msg is None:
                    reason = "Message no longer exists"
                    if self._persist_checkpoints:
                        await record_message(db, self.job_id, msg_id, "skipped", error=reason)
                        await db.commit()
                    await self._broadcast("message_skipped", {"message_id": msg_id, "reason": reason})
                    return _SKIPPED

            self._in_transfer = True
            try:
                logger.debug("Transferring msg #%d (mode=%s)", msg_id, self._effective_mode)
                result = await self._transfer_message(
                    db, source_client, dest_client, dest_entity, source_entity_b, msg_id, msg, self._effective_mode
                )
                # Make the outcome durable before anything else can interrupt:
                # a message that was sent must never be sent again.
                if self._persist_checkpoints and db:
                    await db.commit()
            finally:
                self._in_transfer = False

            if result != _RETRY_AS_COPY:
                return result

    async def _transfer_message(
        self,
        db,
        source_client,
        dest_client,
        dest_entity,
        source_entity_b,
        msg_id: int,
        msg,
        mode: str,
    ) -> str:
        """Transfer a single message using strategy-based error recovery.

        Forwarding works from *msg_id* alone; *msg* is the message object and
        is only needed (and only given) in copy mode.
        """
        max_attempts = 3
        attempt = 0  # failed attempts that count against max_attempts; waiting out a FloodWait is not one
        while True:
            try:
                if mode == "forward":
                    await dest_client.forward_messages(dest_entity, msg_id, source_entity_b)
                elif mode == "relay_forward":
                    relay_result = await source_client.forward_messages(self._relay_a, msg_id, self._source_entity_a)
                    # forward_messages returns a single Message for a single ID, not a list
                    relay_msg_id = relay_result.id if not isinstance(relay_result, list) else relay_result[0].id
                    self._pending_relay_ids.append(relay_msg_id)
                    await dest_client.forward_messages(dest_entity, relay_msg_id, self._relay_b)
                else:
                    await self._copy_message(dest_client, dest_entity, msg)

                if self._persist_checkpoints:
                    await record_message(db, self.job_id, msg_id, "done")
                await self._broadcast("message_transferred", {"message_id": msg_id})
                return _DONE

            except _TransferCancelled:
                return _CANCELLED

            except Exception as exc:
                # Intercept ChatForwardsRestrictedError in relay_forward mode
                if mode == "relay_forward" and isinstance(exc, tg_errors.ChatForwardsRestrictedError):
                    logger.warning("Source chat forbids forwarding, downgrading to copy mode")
                    self._effective_mode = "copy"
                    self.progress.mode = "copy"
                    return _RETRY_AS_COPY  # the caller reads the message and copies it

                strategy, reason = classify(exc)
                logger.warning("msg %d attempt %d: %s → %s", msg_id, attempt + 1, reason, strategy)

                if strategy == Strategy.fail:
                    auth_errors = (
                        tg_errors.AuthKeyUnregisteredError,
                        tg_errors.UserDeactivatedBanError,
                        tg_errors.UserDeactivatedError,
                    )
                    if isinstance(exc, auth_errors):
                        await self._broadcast("auth_expired", {"reason": reason})
                    raise  # propagate to _run_inner()

                if strategy == Strategy.skip:
                    if self._persist_checkpoints:
                        await record_message(db, self.job_id, msg_id, "skipped", error=reason)
                    await self._broadcast("message_skipped", {"message_id": msg_id, "reason": reason})
                    return _SKIPPED

                if strategy == Strategy.pause:
                    # FloodWait-specific handling
                    if isinstance(exc, tg_errors.FloodWaitError):
                        await self._wait_out_flood(exc)
                        if self._cancelled:
                            return _CANCELLED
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
                if attempt >= max_attempts:
                    if self._persist_checkpoints:
                        await record_message(db, self.job_id, msg_id, "failed", error=reason)
                    await self._broadcast("message_failed", {"message_id": msg_id, "error": reason})
                    return _FAILED
                await self._sleep(2 ** (attempt - 1))
                if self._cancelled:
                    return _CANCELLED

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

    async def _copy_message(self, dest_client, dest_entity, msg) -> None:
        """Download media from source, re-send via dest account."""
        await copy_message(
            dest_client,
            dest_entity,
            msg,
            progress_cb=self._make_progress_cb,
            upload_limit=self._UPLOAD_LIMIT,
        )

    def _get_op_type(self, has_file: bool) -> str:
        if self._effective_mode == "forward":
            return "forward"
        if self._effective_mode == "relay_forward":
            return "relay_forward"
        return "copy_file" if has_file else "copy_text"
