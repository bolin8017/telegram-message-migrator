import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import aiosqlite

from .config import get_settings
from .models import TransferJobCreate

_CREATE_TABLES = """
CREATE TABLE IF NOT EXISTS transfers (
    id TEXT PRIMARY KEY,
    source_chat_id INTEGER NOT NULL,
    dest_chat_id INTEGER,
    mode TEXT NOT NULL DEFAULT 'forward',
    target_type TEXT NOT NULL DEFAULT 'saved_messages',
    status TEXT NOT NULL DEFAULT 'pending',
    config_json TEXT NOT NULL DEFAULT '{}',
    total_messages INTEGER NOT NULL DEFAULT 0,
    transferred_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transfer_id TEXT NOT NULL REFERENCES transfers(id),
    source_msg_id INTEGER NOT NULL,
    dest_msg_id INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(transfer_id, source_msg_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_transfer ON messages(transfer_id);
CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(transfer_id, status);
"""

_MULTI_USER_TABLES = """
CREATE TABLE IF NOT EXISTS user_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    session_token_hash TEXT NOT NULL UNIQUE,
    encrypted_session_a BLOB,
    encrypted_session_b BLOB,
    encrypted_credentials BLOB,
    encryption_version INTEGER NOT NULL DEFAULT 1,
    user_agent_hash TEXT,
    ip_prefix TEXT,
    created_at TEXT NOT NULL,
    last_active TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_sessions_user_id ON user_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_user_sessions_last_active ON user_sessions(last_active);
"""

# `user_token` holds the relay group's owner: the pair of Telegram account ids
# ("<account A id>:<account B id>") that uses it. The column keeps its old name.
_RELAY_GROUPS_TABLE = """
CREATE TABLE IF NOT EXISTS relay_groups (
    user_token TEXT PRIMARY KEY,
    group_id   INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

# `account` holds the Telegram user id (as text) of the account that read the
# dates. It is the cache's owner: two accounts can have a chat with the same id.
_CHAT_DATE_CACHE_TABLE = """
CREATE TABLE IF NOT EXISTS chat_date_cache (
    account TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    year INTEGER NOT NULL,
    month INTEGER NOT NULL,
    dates_json TEXT NOT NULL,
    cached_at TEXT NOT NULL,
    PRIMARY KEY (account, chat_id, year, month)
);
"""


async def get_db() -> aiosqlite.Connection:
    settings = get_settings()
    db = await aiosqlite.connect(settings.db_path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys=ON")
    if not settings.single_user_mode:
        await db.execute("PRAGMA secure_delete=ON")
    return db


class SchemaVersionError(RuntimeError):
    """The database was written by a build with a newer schema than this one."""


def _statements(script: str) -> list[str]:
    return [stmt.strip() for stmt in script.split(";") if stmt.strip()]


# Ordered schema migrations. ``PRAGMA user_version`` stores how many have been
# applied, so the list is append-only: never edit or reorder an entry that has
# shipped, add a new one. Each entry is a list of SQL statements that run in
# one transaction together with the version bump.
#
# Both operating modes share one schema; a mode simply leaves the other's
# tables empty.
_MIGRATIONS: list[list[str]] = [
    # 1: the schema as it stood before versioning (IF NOT EXISTS makes this a
    #    no-op on tables an existing database already has).
    [
        *_statements(_CREATE_TABLES),
        *_statements(_MULTI_USER_TABLES),
        *_statements(_RELAY_GROUPS_TABLE),
        *_statements(_CHAT_DATE_CACHE_TABLE),
    ],
    # 2: user_sessions.key_id — the value the row's encryption key is derived
    #    from. Until now that was user_id, which changed at login and left
    #    earlier blobs encrypted under a key the row could no longer derive.
    #    Existing rows were encrypted with their current user_id.
    [
        "ALTER TABLE user_sessions ADD COLUMN key_id INTEGER",
        "UPDATE user_sessions SET key_id = user_id",
    ],
    # 3: chat_date_cache.tz — cached days are counted in the user's time zone,
    #    so the zone is part of the key. The old rows were UTC days under no
    #    stated zone; it is a cache, so it is rebuilt rather than converted.
    [
        "DROP TABLE chat_date_cache",
        """CREATE TABLE chat_date_cache (
               account TEXT NOT NULL,
               chat_id INTEGER NOT NULL,
               year INTEGER NOT NULL,
               month INTEGER NOT NULL,
               tz TEXT NOT NULL,
               dates_json TEXT NOT NULL,
               cached_at TEXT NOT NULL,
               PRIMARY KEY (account, chat_id, year, month, tz)
           )""",
    ],
    # 4: a transfer's route. "Already transferred" used to be decided by source
    #    chat id (and destination chat id unless that was Saved Messages), with
    #    no notion of which Telegram accounts were involved. The account ids
    #    stay NULL on existing rows until the first job adopts them (see
    #    adopt_unrouted_transfers).
    [
        "ALTER TABLE transfers ADD COLUMN source_account_id INTEGER",
        "ALTER TABLE transfers ADD COLUMN dest_account_id INTEGER",
        "CREATE INDEX idx_transfers_route ON transfers(source_account_id, source_chat_id, dest_account_id)",
    ],
    # 5: transfers.owner_user_id — the hosted user a job belongs to (the
    #    user_id of their session rows). Hosted jobs are recorded from this
    #    version on; NULL marks a single-user instance's rows, which is what
    #    every existing row is.
    [
        "ALTER TABLE transfers ADD COLUMN owner_user_id INTEGER",
        "CREATE INDEX idx_transfers_owner ON transfers(owner_user_id)",
    ],
    # 6: transfers.batch_id / batch_position — jobs created together to run one
    #    after another (a queue of chats). NULL for a job started on its own.
    [
        "ALTER TABLE transfers ADD COLUMN batch_id TEXT",
        "ALTER TABLE transfers ADD COLUMN batch_position INTEGER",
        "CREATE INDEX idx_transfers_batch ON transfers(batch_id)",
    ],
]

SCHEMA_VERSION = len(_MIGRATIONS)


async def _migrate(db: aiosqlite.Connection) -> None:
    cursor = await db.execute("PRAGMA user_version")
    current = (await cursor.fetchone())[0]
    if current > SCHEMA_VERSION:
        raise SchemaVersionError(
            f"Database schema version {current} is newer than this build supports ({SCHEMA_VERSION}). "
            "Deploy a newer image, or restore a backup taken before the upgrade."
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        await db.execute("BEGIN")
        try:
            for statement in _MIGRATIONS[version - 1]:
                await db.execute(statement)
            # PRAGMA takes no bound parameters; `version` is a loop integer.
            await db.execute(f"PRAGMA user_version = {version}")  # nosec B608
        except BaseException:
            await db.rollback()
            raise
        await db.commit()


async def init_db() -> None:
    settings = get_settings()
    db = await aiosqlite.connect(settings.db_path)
    try:
        await db.execute("PRAGMA journal_mode=WAL")
        if not settings.single_user_mode:
            await db.execute("PRAGMA secure_delete=ON")
        await _migrate(db)
        # No job survives a restart of the process: whatever was still under
        # way was cut short. The dashboard offers to continue such a job.
        await db.execute(
            """UPDATE transfers SET status='interrupted', updated_at=?
               WHERE status IN ('queued', 'pending', 'running', 'paused')""",
            (_now(),),
        )
        # Rows written before the cache was keyed by Telegram user id used the
        # slot name as owner; they can no longer be attributed to an account.
        await db.execute("DELETE FROM chat_date_cache WHERE account IN ('account_a', 'account_b')")
        await db.commit()
    finally:
        await db.close()


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def create_transfer(
    db: aiosqlite.Connection,
    transfer_id: str,
    source_chat_id: int,
    dest_chat_id: int | None,
    mode: str,
    target_type: str,
    config: dict,
    owner_user_id: int | None = None,
) -> None:
    """Record a new job. *owner_user_id* is the hosted user it belongs to (None: single-user)."""
    await db.execute(
        """INSERT INTO transfers
           (id, source_chat_id, dest_chat_id, mode, target_type, config_json, owner_user_id, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            transfer_id,
            source_chat_id,
            dest_chat_id,
            mode,
            target_type,
            json.dumps(config),
            owner_user_id,
            _now(),
            _now(),
        ),
    )
    await db.commit()


async def create_transfer_batch(
    db: aiosqlite.Connection,
    batch_id: str,
    jobs: list[tuple[str, TransferJobCreate]],
    *,
    source_account_id: int | None,
    dest_account_id: int | None,
    owner_user_id: int | None = None,
) -> None:
    """Record jobs (id and settings) that run one after another, all waiting for their turn."""
    now = _now()
    await db.executemany(
        """INSERT INTO transfers
           (id, source_chat_id, dest_chat_id, mode, target_type, status, config_json, source_account_id,
            dest_account_id, owner_user_id, batch_id, batch_position, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                job_id,
                config.source_chat_id,
                config.target_chat_id,
                config.mode.value,
                config.target_type.value,
                config.model_dump_json(),
                source_account_id,
                dest_account_id,
                owner_user_id,
                batch_id,
                position,
                now,
                now,
            )
            for position, (job_id, config) in enumerate(jobs)
        ],
    )
    await db.commit()


async def set_transfers_status(db: aiosqlite.Connection, job_ids: list[str], status: str) -> None:
    """Move jobs that are not running (any more) to *status*."""
    now = _now()
    await db.executemany(
        "UPDATE transfers SET status = ?, updated_at = ? WHERE id = ?",
        [(status, now, job_id) for job_id in job_ids],
    )
    await db.commit()


async def update_transfer_status(
    db: aiosqlite.Connection,
    transfer_id: str,
    status: str,
    **counters: int,
) -> None:
    sets = ["status = ?", "updated_at = ?"]
    vals: list = [status, _now()]
    for col in ("total_messages", "transferred_count", "failed_count", "skipped_count"):
        if col in counters:
            sets.append(f"{col} = ?")
            vals.append(counters[col])
    vals.append(transfer_id)
    # sets contents are fixed column names from a literal allowlist; user values use ? placeholders.
    await db.execute(f"UPDATE transfers SET {', '.join(sets)} WHERE id = ?", vals)  # nosec B608
    await db.commit()


async def record_message(
    db: aiosqlite.Connection,
    transfer_id: str,
    source_msg_id: int,
    status: str,
    dest_msg_id: int | None = None,
    error: str | None = None,
) -> None:
    await db.execute(
        """INSERT INTO messages (transfer_id, source_msg_id, dest_msg_id, status, error, created_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(transfer_id, source_msg_id) DO UPDATE SET
             status=excluded.status, dest_msg_id=excluded.dest_msg_id,
             error=excluded.error""",
        (transfer_id, source_msg_id, dest_msg_id, status, error, _now()),
    )


async def get_processed_msg_ids(db: aiosqlite.Connection, transfer_id: str) -> set[int]:
    cursor = await db.execute(
        "SELECT source_msg_id FROM messages WHERE transfer_id = ? AND status IN ('done', 'skipped')",
        (transfer_id,),
    )
    rows = await cursor.fetchall()
    return {row[0] for row in rows}


async def set_transfer_route(
    db: aiosqlite.Connection, transfer_id: str, source_account_id: int, dest_account_id: int
) -> None:
    """Record which Telegram accounts a transfer reads from and writes to."""
    await db.execute(
        "UPDATE transfers SET source_account_id = ?, dest_account_id = ? WHERE id = ?",
        (source_account_id, dest_account_id, transfer_id),
    )
    await db.commit()


async def set_transfer_destination(db: aiosqlite.Connection, transfer_id: str, dest_chat_id: int) -> None:
    """Record the chat a transfer writes to, once it is known."""
    await db.execute("UPDATE transfers SET dest_chat_id = ? WHERE id = ?", (dest_chat_id, transfer_id))
    await db.commit()


async def is_transfer_destination(db: aiosqlite.Connection, chat_id: int) -> bool:
    """Whether any recorded transfer writes to this chat."""
    cursor = await db.execute("SELECT 1 FROM transfers WHERE dest_chat_id = ? LIMIT 1", (chat_id,))
    return await cursor.fetchone() is not None


async def get_created_chat(
    db: aiosqlite.Connection,
    source_account_id: int,
    source_chat_id: int,
    dest_account_id: int,
    owner_user_id: int | None = None,
) -> int | None:
    """The chat an earlier job of this owner created in the destination account for this source chat."""
    cursor = await db.execute(
        """SELECT dest_chat_id FROM transfers
           WHERE source_account_id = ? AND source_chat_id = ? AND dest_account_id = ? AND owner_user_id IS ?
             AND target_type = 'new_chat' AND dest_chat_id IS NOT NULL
           ORDER BY created_at DESC LIMIT 1""",
        (source_account_id, source_chat_id, dest_account_id, owner_user_id),
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def adopt_unrouted_transfers(
    db: aiosqlite.Connection, source_slot: str, source_account_id: int, dest_account_id: int
) -> None:
    """Give transfers recorded before routes existed the accounts now in their slots.

    Those rows only know which slot ("account_a" / "account_b") they read
    from. Treating them as belonging to the accounts logged in today keeps
    their messages from being sent again after the upgrade; it is wrong only
    if the user has since logged different Telegram accounts into the slots.

    Single-user instances only: such rows have no owner, and a hosted user
    must never inherit them.
    """
    await db.execute(
        """UPDATE transfers SET source_account_id = ?, dest_account_id = ?
           WHERE source_account_id IS NULL AND owner_user_id IS NULL
             AND COALESCE(json_extract(config_json, '$.source_account'), 'account_a') = ?""",
        (source_account_id, dest_account_id, source_slot),
    )
    await db.commit()


async def get_done_msg_ids_for_route(
    db: aiosqlite.Connection,
    source_account_id: int,
    source_chat_id: int,
    dest_account_id: int,
    target_type: str,
    dest_chat_id: int | None,
    owner_user_id: int | None = None,
) -> set[int]:
    """Message ids already transferred along exactly this route, by any job of this owner.

    A route is: this Telegram account's chat, to that Telegram account's
    Saved Messages or specific chat. The same chat sent elsewhere, or a chat
    with the same id read from another account, is a different route.
    Records of another hosted user, or of a single-user instance (no owner),
    never count for a hosted user, and the other way round.
    """
    cursor = await db.execute(
        """SELECT m.source_msg_id FROM messages m
           JOIN transfers t ON m.transfer_id = t.id
           WHERE t.source_account_id = ? AND t.source_chat_id = ? AND t.dest_account_id = ?
             AND t.target_type = ? AND t.dest_chat_id IS ? AND t.owner_user_id IS ?
             AND m.status = 'done'""",
        (source_account_id, source_chat_id, dest_account_id, target_type, dest_chat_id, owner_user_id),
    )
    rows = await cursor.fetchall()
    return {row[0] for row in rows}


async def get_dest_msg_id_for_route(
    db: aiosqlite.Connection,
    source_account_id: int,
    source_chat_id: int,
    dest_account_id: int,
    target_type: str,
    dest_chat_id: int | None,
    owner_user_id: int | None = None,
    *,
    source_msg_id: int,
) -> int | None:
    """The id a message got at the destination of this route, if it was transferred and the id is known."""
    cursor = await db.execute(
        """SELECT m.dest_msg_id FROM transfers t
           JOIN messages m ON m.transfer_id = t.id AND m.source_msg_id = ?
           WHERE t.source_account_id = ? AND t.source_chat_id = ? AND t.dest_account_id = ?
             AND t.target_type = ? AND t.dest_chat_id IS ? AND t.owner_user_id IS ?
             AND m.status = 'done' AND m.dest_msg_id IS NOT NULL
           ORDER BY m.id DESC LIMIT 1""",
        (source_msg_id, source_account_id, source_chat_id, dest_account_id, target_type, dest_chat_id, owner_user_id),
    )
    row = await cursor.fetchone()
    return row[0] if row else None


async def get_recent_sends(db: aiosqlite.Connection, owner_user_id: int | None, since: datetime) -> list[datetime]:
    """When each message that this owner's jobs transferred since *since* was sent, oldest first."""
    cursor = await db.execute(
        """SELECT m.created_at FROM messages m
           JOIN transfers t ON m.transfer_id = t.id
           WHERE t.owner_user_id IS ? AND m.status = 'done' AND m.created_at >= ?
           ORDER BY m.created_at""",
        (owner_user_id, since.isoformat()),
    )
    return [datetime.fromisoformat(row[0]) for row in await cursor.fetchall()]


async def delete_transfers_of_owner(db: aiosqlite.Connection, owner_user_id: int) -> None:
    """Remove every job record, with its message ids, of one hosted user."""
    await db.execute(
        "DELETE FROM messages WHERE transfer_id IN (SELECT id FROM transfers WHERE owner_user_id = ?)",
        (owner_user_id,),
    )
    await db.execute("DELETE FROM transfers WHERE owner_user_id = ?", (owner_user_id,))
    await db.commit()


_ORPHANED_TRANSFERS = """owner_user_id IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM user_sessions s WHERE s.user_id = transfers.owner_user_id)"""


async def delete_orphaned_transfers(db: aiosqlite.Connection) -> int:
    """Remove the job records of hosted users who have no session left; returns how many jobs.

    A hosted user's records live as long as one of their sessions does.
    Rows without an owner belong to a single-user instance and are kept.
    """
    # The condition is a module constant, not caller input.
    await db.execute(
        f"DELETE FROM messages WHERE transfer_id IN (SELECT id FROM transfers WHERE {_ORPHANED_TRANSFERS})"  # nosec B608
    )
    cursor = await db.execute(f"DELETE FROM transfers WHERE {_ORPHANED_TRANSFERS}")  # nosec B608
    await db.commit()
    return cursor.rowcount


async def get_interrupted_transfer(db: aiosqlite.Connection, owner_user_id: int | None) -> dict | None:
    """The owner's most recent job that a restart cut short, if any."""
    cursor = await db.execute(
        # The row's own counter is only written when a job pauses or ends; the
        # message records are what was actually transferred.
        """SELECT id, source_chat_id, mode, total_messages, updated_at, batch_id,
                  (SELECT COUNT(*) FROM messages m WHERE m.transfer_id = transfers.id AND m.status = 'done')
                      AS transferred_count
           FROM transfers WHERE status = 'interrupted' AND owner_user_id IS ?
           ORDER BY updated_at DESC, created_at DESC, batch_position LIMIT 1""",
        (owner_user_id,),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def get_interrupted_group(db: aiosqlite.Connection, transfer_id: str, owner_user_id: int | None) -> list[dict]:
    """An interrupted job of this owner together with the rest of its queue that is interrupted too, in order.

    A job started on its own is a group of one. Empty if there is no such job.
    """
    cursor = await db.execute(
        """SELECT id, source_chat_id, config_json, source_account_id, dest_account_id, batch_id FROM transfers
           WHERE status = 'interrupted' AND owner_user_id IS ?
             AND (id = ? OR batch_id = (SELECT batch_id FROM transfers WHERE id = ?))
           ORDER BY batch_position""",
        (owner_user_id, transfer_id, transfer_id),
    )
    rows = [dict(row) for row in await cursor.fetchall()]
    # The id itself must be one of them: another owner's id names nothing here.
    return rows if any(row["id"] == transfer_id for row in rows) else []


async def close_interrupted_transfers(
    db: aiosqlite.Connection, transfer_ids: list[str], owner_user_id: int | None, status: str
) -> bool:
    """Move the owner's interrupted jobs to *status*; False if any was not theirs or no longer interrupted.

    All or nothing, and conditional on the rows still being interrupted, so
    of two requests to continue the same jobs only one succeeds.
    """
    now = _now()
    closed = 0
    for transfer_id in transfer_ids:
        cursor = await db.execute(
            """UPDATE transfers SET status = ?, updated_at = ?
               WHERE id = ? AND status = 'interrupted' AND owner_user_id IS ?""",
            (status, now, transfer_id, owner_user_id),
        )
        closed += cursor.rowcount
    if closed != len(transfer_ids) or not closed:
        await db.rollback()
        return False
    await db.commit()
    return True


async def reopen_interrupted_transfers(db: aiosqlite.Connection, transfer_ids: list[str]) -> None:
    """Offer jobs again whose continuation did not start."""
    await db.executemany("UPDATE transfers SET status = 'interrupted' WHERE id = ?", [(i,) for i in transfer_ids])
    await db.commit()


async def get_transfer_history(
    db: aiosqlite.Connection, owner_user_id: int | None, limit: int = 50, offset: int = 0
) -> list[dict]:
    """The owner's jobs, newest first; the chats of one queue stay together, in their order.

    A job writes its counters when it ends. One that is running or was cut
    short has only its message records to count. A finished one has skipped
    more messages than it has records of: those its filters left out.
    """
    counts = ", ".join(
        f"""MAX({outcome}_count, (SELECT COUNT(*) FROM messages m
            WHERE m.transfer_id = transfers.id AND m.status = '{recorded_as}')) AS {outcome}_count"""
        for outcome, recorded_as in (("transferred", "done"), ("failed", "failed"), ("skipped", "skipped"))
    )
    cursor = await db.execute(
        # The inserted text is made of the constants above.
        f"""SELECT id, source_chat_id, dest_chat_id, mode, target_type, batch_id,
                  COALESCE(json_extract(config_json, '$.source_account'), 'account_a') AS source_account,
                  status, total_messages, {counts},
                  created_at, updated_at
           FROM transfers WHERE owner_user_id IS ?
           ORDER BY created_at DESC, batch_id, batch_position LIMIT ? OFFSET ?""",  # nosec B608
        (owner_user_id, limit, offset),
    )
    rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def get_transfer_count(db: aiosqlite.Connection, owner_user_id: int | None) -> int:
    cursor = await db.execute("SELECT COUNT(*) FROM transfers WHERE owner_user_id IS ?", (owner_user_id,))
    row = await cursor.fetchone()
    return row[0] if row else 0


async def get_transfer_settings(
    db: aiosqlite.Connection, transfer_id: str, owner_user_id: int | None, *, whole_batch: bool = False
) -> list[dict]:
    """What is needed to run a job of this owner again, or (*whole_batch*) every job of its queue, in order.

    Empty if the owner has no such job.
    """
    cursor = await db.execute(
        """SELECT id, source_chat_id, config_json, source_account_id, dest_account_id, batch_id FROM transfers
           WHERE id = ? AND owner_user_id IS ?""",
        (transfer_id, owner_user_id),
    )
    row = await cursor.fetchone()
    if row is None:
        return []
    if not whole_batch or row["batch_id"] is None:
        return [dict(row)]
    cursor = await db.execute(
        """SELECT id, source_chat_id, config_json, source_account_id, dest_account_id, batch_id FROM transfers
           WHERE batch_id = ? AND owner_user_id IS ? ORDER BY batch_position""",
        (row["batch_id"], owner_user_id),
    )
    return [dict(row) for row in await cursor.fetchall()]


async def get_unsent_messages(db: aiosqlite.Connection, transfer_id: str, limit: int) -> list[dict]:
    """Messages a job tried to send and could not, with the reason. The caller checks who owns the job."""
    cursor = await db.execute(
        """SELECT source_msg_id, status, error FROM messages
           WHERE transfer_id = ? AND status != 'done' ORDER BY source_msg_id LIMIT ?""",
        (transfer_id, limit),
    )
    return [dict(row) for row in await cursor.fetchall()]


# ---------------------------------------------------------------------------
# Multi-user session CRUD
# ---------------------------------------------------------------------------


async def create_user_session(
    db: aiosqlite.Connection,
    user_id: int,
    session_token_hash: str,
    encrypted_session_a: bytes | None,
    encrypted_session_b: bytes | None,
    encrypted_credentials: bytes | None,
    encryption_version: int,
    user_agent_hash: str | None,
    ip_prefix: str | None,
    key_id: int | None = None,
) -> None:
    """Insert a session row.

    *key_id* is what the row's encryption key is derived from; it never
    changes afterwards. It defaults to *user_id*, the placeholder a session
    carries until account A logs in.
    """
    now = _now()
    await db.execute(
        """INSERT INTO user_sessions
           (user_id, key_id, session_token_hash, encrypted_session_a, encrypted_session_b,
            encrypted_credentials, encryption_version, user_agent_hash, ip_prefix,
            created_at, last_active)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            user_id,
            user_id if key_id is None else key_id,
            session_token_hash,
            encrypted_session_a,
            encrypted_session_b,
            encrypted_credentials,
            encryption_version,
            user_agent_hash,
            ip_prefix,
            now,
            now,
        ),
    )
    await db.commit()


async def get_user_session(db: aiosqlite.Connection, session_token_hash: str) -> dict | None:
    cursor = await db.execute(
        "SELECT * FROM user_sessions WHERE session_token_hash = ?",
        (session_token_hash,),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def get_user_session_by_user_id(db: aiosqlite.Connection, user_id: int) -> list[dict]:
    cursor = await db.execute(
        "SELECT * FROM user_sessions WHERE user_id = ? ORDER BY last_active DESC",
        (user_id,),
    )
    rows = await cursor.fetchall()
    return [dict(row) for row in rows]


async def get_user_session_count(db: aiosqlite.Connection, user_id: int) -> int:
    cursor = await db.execute(
        "SELECT COUNT(*) FROM user_sessions WHERE user_id = ?",
        (user_id,),
    )
    row = await cursor.fetchone()
    return row[0] if row else 0


async def update_session_last_active(
    db: aiosqlite.Connection,
    session_token_hash: str,
    when: datetime | None = None,
) -> None:
    await db.execute(
        "UPDATE user_sessions SET last_active = ? WHERE session_token_hash = ?",
        (when.isoformat() if when else _now(), session_token_hash),
    )
    await db.commit()


async def set_session_user_id(db: aiosqlite.Connection, session_token_hash: str, user_id: int) -> None:
    """Record the Telegram id of the session's account A (drives the per-user limit)."""
    await db.execute(
        "UPDATE user_sessions SET user_id = ?, last_active = ? WHERE session_token_hash = ?",
        (user_id, _now(), session_token_hash),
    )
    await db.commit()


async def update_session_data(
    db: aiosqlite.Connection,
    session_token_hash: str,
    encrypted_session_a: bytes | None = None,
    encrypted_session_b: bytes | None = None,
    encrypted_credentials: bytes | None = None,
) -> None:
    sets: list[str] = []
    vals: list = []
    if encrypted_session_a is not None:
        sets.append("encrypted_session_a = ?")
        vals.append(encrypted_session_a)
    if encrypted_session_b is not None:
        sets.append("encrypted_session_b = ?")
        vals.append(encrypted_session_b)
    if encrypted_credentials is not None:
        sets.append("encrypted_credentials = ?")
        vals.append(encrypted_credentials)
    if not sets:
        return
    sets.append("last_active = ?")
    vals.append(_now())
    vals.append(session_token_hash)
    # sets contents are fixed column names from a literal allowlist; user values use ? placeholders.
    await db.execute(
        f"UPDATE user_sessions SET {', '.join(sets)} WHERE session_token_hash = ?",  # nosec B608
        vals,
    )
    await db.commit()


async def clear_session_account(db: aiosqlite.Connection, session_token_hash: str, account: str) -> None:
    """Forget the stored Telegram session of one account slot (after logout)."""
    column = {"account_a": "encrypted_session_a", "account_b": "encrypted_session_b"}[account]
    # column comes from the literal mapping above; the value uses a ? placeholder.
    await db.execute(
        f"UPDATE user_sessions SET {column} = NULL WHERE session_token_hash = ?",  # nosec B608
        (session_token_hash,),
    )
    await db.commit()


async def delete_user_session(db: aiosqlite.Connection, session_token_hash: str) -> None:
    await db.execute(
        "DELETE FROM user_sessions WHERE session_token_hash = ?",
        (session_token_hash,),
    )
    await db.commit()


async def delete_user_sessions_by_user_id(db: aiosqlite.Connection, user_id: int) -> None:
    await db.execute(
        "DELETE FROM user_sessions WHERE user_id = ?",
        (user_id,),
    )
    await db.commit()


async def cleanup_expired_sessions(db: aiosqlite.Connection, expiry_days: int) -> int:
    cutoff = (datetime.now(UTC) - timedelta(days=expiry_days)).isoformat()
    cursor = await db.execute(
        "DELETE FROM user_sessions WHERE last_active < ?",
        (cutoff,),
    )
    await db.commit()
    return cursor.rowcount


async def cleanup_unfinished_sessions(db: aiosqlite.Connection, max_age: timedelta) -> int:
    """Delete sessions that never completed a Telegram login and went quiet."""
    cutoff = (datetime.now(UTC) - max_age).isoformat()
    cursor = await db.execute(
        """DELETE FROM user_sessions
           WHERE encrypted_session_a IS NULL AND encrypted_session_b IS NULL AND last_active < ?""",
        (cutoff,),
    )
    await db.commit()
    return cursor.rowcount


async def get_session_token_hashes(db: aiosqlite.Connection) -> set[str]:
    cursor = await db.execute("SELECT session_token_hash FROM user_sessions")
    return {row[0] for row in await cursor.fetchall()}


# ---------------------------------------------------------------------------
# Relay group CRUD
# ---------------------------------------------------------------------------


async def get_relay_group(db: aiosqlite.Connection, user_token: str) -> dict | None:
    cursor = await db.execute("SELECT * FROM relay_groups WHERE user_token = ?", (user_token,))
    row = await cursor.fetchone()
    return dict(row) if row else None


async def save_relay_group(db: aiosqlite.Connection, user_token: str, group_id: int) -> None:
    await db.execute(
        """INSERT INTO relay_groups (user_token, group_id, created_at)
           VALUES (?, ?, ?)
           ON CONFLICT(user_token) DO UPDATE SET group_id=excluded.group_id, created_at=excluded.created_at""",
        (user_token, group_id, _now()),
    )
    await db.commit()


async def delete_relay_group_record(db: aiosqlite.Connection, user_token: str) -> None:
    await db.execute("DELETE FROM relay_groups WHERE user_token = ?", (user_token,))
    await db.commit()


# ---------------------------------------------------------------------------
# Chat date cache helpers
# ---------------------------------------------------------------------------


async def get_cached_message_dates(
    db: aiosqlite.Connection,
    owner: str,
    chat_id: int,
    year: int,
    month: int,
    tz: str,
    max_age_hours: int = 1,
) -> list[str] | None:
    """Return cached dates or None if cache miss / stale.

    A past month never changes; the current month (in *tz*) goes stale after
    *max_age_hours*.
    """
    cursor = await db.execute(
        """SELECT dates_json, cached_at FROM chat_date_cache
           WHERE account=? AND chat_id=? AND year=? AND month=? AND tz=?""",
        (owner, chat_id, year, month, tz),
    )
    row = await cursor.fetchone()
    if not row:
        return None
    now = datetime.now(UTC)
    local_now = now.astimezone(ZoneInfo(tz))
    is_current_month = year == local_now.year and month == local_now.month
    if is_current_month:
        cached_at = datetime.fromisoformat(row["cached_at"])
        if (now - cached_at) > timedelta(hours=max_age_hours):
            return None
    return json.loads(row["dates_json"])


async def set_cached_message_dates(
    db: aiosqlite.Connection,
    owner: str,
    chat_id: int,
    year: int,
    month: int,
    tz: str,
    dates: list[str],
) -> None:
    await db.execute(
        """INSERT INTO chat_date_cache (account, chat_id, year, month, tz, dates_json, cached_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(account, chat_id, year, month, tz) DO UPDATE SET
             dates_json=excluded.dates_json, cached_at=excluded.cached_at""",
        (owner, chat_id, year, month, tz, json.dumps(dates), _now()),
    )
    await db.commit()


async def delete_cached_message_dates(db: aiosqlite.Connection, owners: list[str]) -> None:
    """Remove every cached date list read by the given Telegram accounts."""
    for owner in owners:
        await db.execute("DELETE FROM chat_date_cache WHERE account = ?", (owner,))
    await db.commit()


async def cleanup_message_date_cache(db: aiosqlite.Connection, max_age: timedelta) -> int:
    cutoff = (datetime.now(UTC) - max_age).isoformat()
    cursor = await db.execute("DELETE FROM chat_date_cache WHERE cached_at < ?", (cutoff,))
    await db.commit()
    return cursor.rowcount
