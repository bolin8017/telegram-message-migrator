"""Transferring several chats one after another.

A queue runs its chats through the caller's one TransferEngine, in order and
at one pace: the rate limiter is not reset between them. Every chat is a job
of its own, recorded when the queue is created, so a restart of the process
leaves a list of what is still to do (see ``get_interrupted_batch``).
"""

import asyncio
import logging
import sqlite3
import uuid
from dataclasses import dataclass, field

from .database import create_transfer_batch, get_db, set_transfers_status
from .models import TransferJobCreate, TransferProgress, TransferStatus
from .telegram_client import opposite_account

logger = logging.getLogger(__name__)

_FINISHED = frozenset({TransferStatus.completed, TransferStatus.failed, TransferStatus.cancelled})


@dataclass
class QueuedChat:
    """One chat of a queue: a job that has run, is running, or waits for its turn."""

    config: TransferJobCreate
    title: str  # for display; kept in memory only
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: TransferStatus = TransferStatus.queued
    progress: TransferProgress = field(default_factory=TransferProgress)


class TransferQueue:
    """The chats one user is transferring, one at a time."""

    def __init__(self, engine, session_manager) -> None:
        self._engine = engine
        self._session_manager = session_manager
        self.batch_id: str = ""
        self.chats: list[QueuedChat] = []
        self.stopped_reason: str | None = None  # why chats were left for later, if they were
        self._owner_user_id: int | None = None
        self._current: QueuedChat | None = None
        self._task: asyncio.Task | None = None
        self._starting = asyncio.Lock()  # held while start() is at work: the task does not exist yet
        self._cancelled = False

    @property
    def is_running(self) -> bool:
        """True from the first chat to the last, including the moments between two chats."""
        return self._starting.locked() or (self._task is not None and not self._task.done())

    async def start(self, chats: list[QueuedChat], owner_user_id: int | None = None) -> str:
        """Record *chats* and begin with the first. *owner_user_id* as in ``TransferEngine.start``."""
        if self.is_running or self._engine.is_running:
            raise RuntimeError("A transfer is already in progress")
        async with self._starting:
            self._cancelled = False
            batch_id = uuid.uuid4().hex
            source_account = chats[0].config.source_account
            source_id = await self._session_manager.get_account_id(source_account)
            dest_id = await self._session_manager.get_account_id(opposite_account(source_account))
            db = await get_db()
            try:
                await create_transfer_batch(
                    db,
                    batch_id,
                    [(chat.job_id, chat.config) for chat in chats],
                    source_account_id=source_id,
                    dest_account_id=dest_id,
                    owner_user_id=owner_user_id,
                )
            finally:
                await db.close()
            self.batch_id = batch_id
            self.chats = chats
            self.stopped_reason = None
            self._owner_user_id = owner_user_id
            self._current = None
            # Cancelled meanwhile: the task then only records that.
            self._task = asyncio.create_task(self._run())
        return batch_id

    # ── Control ───────────────────────────────────────

    async def remove(self, job_id: str) -> bool:
        """Take a chat that has not started out of the queue. False if there is no such chat."""
        for chat in self.chats:
            if chat.job_id == job_id and chat.status == TransferStatus.queued and self.is_running:
                chat.status = TransferStatus.cancelled
                await self._record([chat])
                return True
        return False

    def cancel(self) -> None:
        """Stop the chat in hand and leave out the rest."""
        self._cancelled = True
        if self._engine.is_running:
            self._engine.cancel()

    async def stop(self) -> None:
        """Cancel and wait until the last record is written."""
        if not self.is_running:
            return
        self.cancel()
        await self._wait()

    async def _wait(self) -> None:
        async with self._starting:
            pass  # a queue that is only being started has no task to wait for yet
        if self._task is not None:
            await asyncio.wait({self._task})

    async def interrupt(self) -> None:
        """End without deciding anything: the process is stopping, and the next one offers to continue."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})

    # ── Work ──────────────────────────────────────────

    async def _run(self) -> None:
        first = True
        for chat in self.chats:
            if self._cancelled:
                break
            if chat.status != TransferStatus.queued:
                continue  # removed by the user
            self._current = chat
            chat.status = TransferStatus.running
            try:
                await self._engine.start(chat.config, self._owner_user_id, job_id=chat.job_id, keep_pace=not first)
                if self._cancelled:  # cancelled while the job was being started
                    self._engine.cancel()
                await self._engine.wait()
            except Exception:
                logger.exception("Could not run job %s of the queue", chat.job_id)
                chat.status = TransferStatus.queued
                self.stopped_reason = "Unexpected error"
                break
            if self._engine.status not in _FINISHED:
                return  # interrupted from outside: the process is stopping
            first = False
            chat.status = self._engine.status
            chat.progress = self._engine.progress.model_copy()
            self._current = None
            if self._engine.account_error or self._engine.crashed:
                # The next chat would end the same way. This one and the rest are
                # left for when the account, or this server, works again.
                self.stopped_reason = self._engine.progress.last_error
                chat.status = TransferStatus.queued
                break
        self._current = None

        left = [chat for chat in self.chats if chat.status == TransferStatus.queued]
        for chat in left:
            chat.status = TransferStatus.cancelled if self._cancelled else TransferStatus.interrupted
        try:
            await self._record(left)
        except (OSError, sqlite3.Error):
            # The next start of the server marks them as interrupted.
            logger.exception("Could not record the chats left in the queue")

    async def _record(self, chats: list[QueuedChat]) -> None:
        """Write the status of chats that no job runs for."""
        if not chats:
            return
        db = await get_db()
        try:
            await set_transfers_status(db, [chat.job_id for chat in chats], chats[0].status.value)
        finally:
            await db.close()

    # ── State ─────────────────────────────────────────

    def snapshot(self) -> dict:
        """The queue as the interface shows it."""
        return {
            "batch_id": self.batch_id or None,
            "is_running": self.is_running,
            # Only once the engine has taken it on: before that it has no progress stream.
            "current_job_id": self._engine.job_id if self._is_in_engine(self._current) else None,
            "stopped_reason": self.stopped_reason,
            "chats": [self._describe(chat) for chat in self.chats],
        }

    def _is_in_engine(self, chat: QueuedChat | None) -> bool:
        return chat is not None and self._engine.job_id == chat.job_id

    def _describe(self, chat: QueuedChat) -> dict:
        running = chat is self._current and self._is_in_engine(chat)
        progress = self._engine.progress if running else chat.progress
        return {
            "job_id": chat.job_id,
            "chat_id": chat.config.source_chat_id,
            "title": chat.title,
            "status": self._engine.status.value if running else chat.status.value,
            "total_messages": progress.total_messages,
            "transferred_count": progress.transferred_count,
            "failed_count": progress.failed_count,
            "skipped_count": progress.skipped_count,
            "already_transferred_count": progress.already_transferred_count,
            "remaining_count": progress.remaining_count,
            "error": progress.last_error,
        }
