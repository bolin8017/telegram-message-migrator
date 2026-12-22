from datetime import datetime
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

# ── Auth ──────────────────────────────────────────────


class AccountInfo(BaseModel):
    phone: str
    name: str
    username: str | None = None
    is_authorized: bool = True
    session_expired: bool = False  # distinguish "never logged in" vs "session expired"


class AuthStatusResponse(BaseModel):
    account_a: AccountInfo | None = None
    account_b: AccountInfo | None = None
    has_credentials: bool = False


class SendCodeRequest(BaseModel):
    phone: str


class SubmitCodeRequest(BaseModel):
    code: str
    # phone_code_hash is never sent to the client; it stays on the caller's SessionManager


class Submit2FARequest(BaseModel):
    password: str


# ── Setup (multi-user) ───────────────────────────────


class SetupCredentialsRequest(BaseModel):
    api_id: int
    api_hash: str


# ── Chats ─────────────────────────────────────────────


class ChatInfo(BaseModel):
    id: int
    title: str
    type: Literal["user", "group", "supergroup", "channel"]
    unread_count: int = 0
    last_message_date: datetime | None = None
    is_self: bool = False  # the account's own Saved Messages
    can_post: bool = True  # False for a channel the account only reads


class MessageInfo(BaseModel):
    id: int
    date: datetime
    sender_name: str = ""
    text: str | None = None
    media_type: str | None = None
    media_filename: str | None = None
    media_size: int | None = None
    has_media: bool = False
    reply_to_msg_id: int | None = None


class ChatListResponse(BaseModel):
    chats: list[ChatInfo]


class MessageListResponse(BaseModel):
    messages: list[MessageInfo]
    has_more: bool = False
    total_count: int | None = None


# ── Live Forwarding ───────────────────────────────────


class TransferMode(StrEnum):
    forward = "forward"
    copy = "copy"


class TargetType(StrEnum):
    saved_messages = "saved_messages"
    manual = "manual"
    new_chat = "new_chat"  # a private group or channel made for the source chat (transfer jobs only)


class LiveForwardStart(BaseModel):
    source_chat_id: int
    mode: TransferMode = TransferMode.forward
    target_type: Literal[TargetType.saved_messages, TargetType.manual] = TargetType.saved_messages
    target_chat_id: int | None = None
    include_text: bool = True
    include_media: bool = True
    keyword_whitelist: str = ""
    keyword_blacklist: str = ""


class TransferSettings(BaseModel):
    """What a transfer does, apart from which chat it reads."""

    source_account: Literal["account_a", "account_b"] = "account_a"
    mode: TransferMode = TransferMode.forward
    target_type: TargetType = TargetType.saved_messages
    target_chat_id: int | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    # Message filters
    include_text: bool = True
    include_media: bool = True
    max_file_size_mb: int | None = None  # skip files larger than this
    # Keyword filters (comma-separated strings from form input)
    keyword_whitelist: str = ""  # only transfer if text contains ANY of these
    keyword_blacklist: str = ""  # skip if text contains ANY of these
    # Copy mode: begin each message with who wrote it, and when in this time zone.
    show_origin: bool = False
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, name: str) -> str:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError("Unknown time zone") from exc
        return name

    @model_validator(mode="after")
    def _new_chat_has_no_id_yet(self):
        if self.target_type == TargetType.new_chat:
            self.target_chat_id = None  # the engine creates or finds it
        return self


class TransferJobCreate(TransferSettings):
    source_chat_id: int


class TransferBatchCreate(TransferSettings):
    """Several chats, transferred one after another with the same settings."""

    source_chat_ids: list[int] = Field(min_length=1, max_length=1000)


class TransferStatus(StrEnum):
    queued = "queued"  # waits for the chats before it (transfer_queue.py)
    pending = "pending"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    interrupted = "interrupted"  # cut short without the user asking; can be continued


class TransferProgress(BaseModel):
    total_messages: int = 0
    transferred_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    current_message_id: int | None = None
    percent: float = 0.0
    elapsed_seconds: float = 0.0
    estimated_remaining_seconds: float | None = None
    last_error: str | None = None
    is_rate_limited: bool = False
    rate_limit_wait_seconds: int | None = None
    is_reconnecting: bool = False  # the connection to Telegram is down; the job waits for it
    mode: str | None = None
    # Set when the job's message limit left newer messages untransferred.
    remaining_count: int = 0
    remaining_from: str | None = None  # date (YYYY-MM-DD) of the first message left
    # Messages in the range that an earlier job already transferred along the same
    # route. They are part of skipped_count; this says why they were not sent.
    already_transferred_count: int = 0
    # Set while the job waits at the daily cap: when it sends again (ISO 8601, UTC).
    daily_cap_resume_at: str | None = None


class TransferJob(BaseModel):
    id: str
    created_at: datetime
    updated_at: datetime
    config: TransferJobCreate
    status: TransferStatus = TransferStatus.pending
    progress: TransferProgress = TransferProgress()
