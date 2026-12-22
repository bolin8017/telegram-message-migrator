// TypeScript types matching backend Pydantic models (app/models.py)
// All date fields are ISO 8601 strings (serialized by FastAPI).

// ── Auth ──────────────────────────────────────────────

export type AccountKey = 'account_a' | 'account_b';

export interface AccountInfo {
  phone: string;
  name: string;
  username: string | null;
  is_authorized: boolean;
  session_expired: boolean;
}

export interface AuthStatusResponse {
  account_a: AccountInfo | null;
  account_b: AccountInfo | null;
  has_credentials: boolean;
}

// ── Chats ─────────────────────────────────────────────

export interface ChatInfo {
  id: number;
  title: string;
  type: 'user' | 'group' | 'supergroup' | 'channel';
  unread_count: number;
  last_message_date: string | null;
  /** The account's own Saved Messages. */
  is_self: boolean;
  /** False for a channel the account only reads. */
  can_post: boolean;
}

export interface MessageInfo {
  id: number;
  date: string;
  sender_name: string;
  text: string | null;
  media_type: string | null;
  media_filename: string | null;
  media_size: number | null;
  has_media: boolean;
  reply_to_msg_id: number | null;
}

export interface ChatListResponse {
  chats: ChatInfo[];
}

export interface MessageListResponse {
  messages: MessageInfo[];
  has_more: boolean;
  total_count: number | null;
}

export interface DateRangeResponse {
  earliest: string | null;
  latest: string | null;
  total: number;
}

export interface MessageDatesResponse {
  dates: string[];
}

// ── Transfer ──────────────────────────────────────────

export type TransferMode = 'forward' | 'copy';

/** new_chat: a private group or channel made for the source chat. */
export type TargetType = 'saved_messages' | 'manual' | 'new_chat';

export type TransferStatus =
  | 'queued'
  | 'pending'
  | 'running'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'interrupted';

/** What a transfer does, apart from which chat it reads. */
export interface TransferSettings {
  source_account: AccountKey;
  mode: TransferMode;
  target_type: TargetType;
  target_chat_id?: number;
  date_from?: string;
  date_to?: string;
  include_text: boolean;
  include_media: boolean;
  max_file_size_mb?: number;
  keyword_whitelist: string;
  keyword_blacklist: string;
  /** Copy mode: begin each message with who wrote it, and when in `timezone`. */
  show_origin?: boolean;
  timezone?: string;
}

export interface TransferJobCreate extends TransferSettings {
  source_chat_id: number;
}

/** Several chats, one after another. */
export interface TransferBatchCreate extends TransferSettings {
  source_chat_ids: number[];
}

export interface QueuedChat {
  job_id: string;
  chat_id: number;
  title: string;
  status: TransferStatus;
  total_messages: number;
  transferred_count: number;
  failed_count: number;
  skipped_count: number;
  already_transferred_count: number;
  remaining_count: number;
  error: string | null;
}

/** An earlier transfer of one chat, as recorded. */
export interface HistoryJob {
  id: string;
  source_chat_id: number;
  dest_chat_id: number | null;
  mode: TransferMode;
  target_type: TargetType;
  /** Set for a job that ran together with others. */
  batch_id: string | null;
  source_account: AccountKey;
  /** continued: a later job took over after an interruption. */
  status: TransferStatus | 'continued';
  total_messages: number;
  transferred_count: number;
  failed_count: number;
  skipped_count: number;
  created_at: string;
  updated_at: string;
}

export interface TransferHistory {
  jobs: HistoryJob[];
  page: number;
  total: number;
  has_more: boolean;
}

export interface UnsentMessages {
  messages: { message_id: number; status: string; reason: string | null }[];
  has_more: boolean;
}

/** The current batch, or the last one. */
export interface TransferQueue {
  batch_id: string | null;
  is_running: boolean;
  current_job_id: string | null;
  /** Why chats were left for later, if they were. */
  stopped_reason: string | null;
  chats: QueuedChat[];
}

export interface TransferProgress {
  total_messages: number;
  transferred_count: number;
  failed_count: number;
  skipped_count: number;
  current_message_id: number | null;
  percent: number;
  elapsed_seconds: number;
  estimated_remaining_seconds: number | null;
  last_error: string | null;
  is_rate_limited: boolean;
  rate_limit_wait_seconds: number | null;
  is_reconnecting?: boolean;
  /** Messages the job's limit left untransferred, and the date of the first of them. */
  remaining_count?: number;
  remaining_from?: string | null;
}

/** Not a Pydantic model — derived from route return shape (app/routes/transfer.py). */
export interface TransferStatusResponse {
  job_id: string | null;
  status: TransferStatus | 'idle';
  progress: TransferProgress | null;
  /** The caller's most recent job that a server restart cut short, if any. */
  interrupted?: InterruptedJob | null;
}

export interface InterruptedJob {
  job_id: string;
  source_chat_id: number;
  mode: string;
  transferred_count: number;
  total_messages: number;
  interrupted_at: string;
  /** For a job of a batch: how many of its chats are not finished. */
  chats_left?: number | null;
}

// ── Live Forwarding ───────────────────────────────────

export interface LiveForwardStart {
  source_chat_id: number;
  mode: string;
  target_type: string;
  target_chat_id?: number;
  include_text: boolean;
  include_media: boolean;
  keyword_whitelist: string;
  keyword_blacklist: string;
}

/** Not a Pydantic model — derived from route return shape (app/routes/live.py). */
export interface LiveStatusResponse {
  active: boolean;
  source_chat_id: number | null;
  mode: string | null;
  stats: Record<string, number>;
}

// ── Error ─────────────────────────────────────────────

export interface ApiErrorResponse {
  detail: string;
  wait_seconds?: number;
}
