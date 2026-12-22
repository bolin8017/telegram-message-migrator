import { create } from 'zustand';
import type { TransferStatus, TransferJobCreate } from '../types/api';

export interface BackendProgress {
  total_messages?: number;
  transferred_count?: number;
  failed_count?: number;
  skipped_count?: number;
  percent?: number;
  elapsed_seconds?: number;
  estimated_remaining_seconds?: number | null;
  last_error?: string | null;
  is_rate_limited?: boolean;
  is_reconnecting?: boolean;
  rate_limit_wait_seconds?: number | null;
  remaining_count?: number;
  remaining_from?: string | null;
  mode?: string | null;
  daily_cap_resume_at?: string | null;
  already_transferred_count?: number;
}

/** A file being moved for the message in hand (copy mode). */
export interface FileProgress {
  messageId: number;
  phase: 'download' | 'upload';
  percent: number;
  sizeMb: number;
}

/** A message that was not transferred, and why. */
export interface TransferIssue {
  messageId: number;
  kind: 'skipped' | 'failed';
  reason: string;
}

/** Reasons are kept for the most recent messages only; the count keeps going. */
export const MAX_ISSUES = 100;

interface TransferState {
  /** Set while several chats are transferred one after another; jobId is then the one in hand. */
  batchId: string | null;
  jobId: string | null;
  status: TransferStatus | 'idle';
  config: Partial<TransferJobCreate>;
  // Progress (flat for selector granularity)
  totalMessages: number;
  transferredCount: number;
  failedCount: number;
  skippedCount: number;
  percent: number;
  elapsedSeconds: number;
  estimatedRemainingSeconds: number | null;
  lastError: string | null;
  isRateLimited: boolean;
  /** The server's connection to Telegram is down; the job waits for it. */
  isReconnecting: boolean;
  rateLimitWaitSeconds: number | null;
  /** Messages the job's limit left untransferred, and the date of the first of them. */
  remainingCount: number;
  remainingFrom: string | null;
  /** How messages are actually being transferred: forward, relay_forward or copy. */
  mode: string | null;
  /** Messages in the range that an earlier job already transferred (part of skippedCount). */
  alreadyTransferredCount: number;
  /** Set while the job waits at the daily cap: the instant (ISO 8601) it sends again. */
  dailyCapResumeAt: string | null;
  fileProgress: FileProgress | null;
  /** The most recent skipped or failed messages (at most MAX_ISSUES) and how many there were in all. */
  issues: TransferIssue[];
  issueCount: number;
  // Actions
  /** Show a job that just started, from zero. */
  showJob: (jobId: string) => void;
  /** Show a batch that just started, or that the server still runs. */
  showBatch: (batchId: string) => void;
  setJobId: (id: string | null) => void;
  setStatus: (status: TransferStatus | 'idle') => void;
  setConfig: (config: Partial<TransferJobCreate>) => void;
  updateProgress: (progress: BackendProgress) => void;
  setFileProgress: (progress: FileProgress | null) => void;
  addIssue: (issue: TransferIssue) => void;
  reset: () => void;
}

const initialState = {
  batchId: null as string | null,
  jobId: null as string | null,
  status: 'idle' as TransferStatus | 'idle',
  config: {} as Partial<TransferJobCreate>,
  totalMessages: 0,
  transferredCount: 0,
  failedCount: 0,
  skippedCount: 0,
  percent: 0,
  elapsedSeconds: 0,
  estimatedRemainingSeconds: null as number | null,
  lastError: null as string | null,
  isRateLimited: false,
  isReconnecting: false,
  rateLimitWaitSeconds: null as number | null,
  remainingCount: 0,
  remainingFrom: null as string | null,
  mode: null as string | null,
  dailyCapResumeAt: null as string | null,
  alreadyTransferredCount: 0,
  fileProgress: null as FileProgress | null,
  issues: [] as TransferIssue[],
  issueCount: 0,
};

export const useTransferStore = create<TransferState>()((set) => ({
  ...initialState,
  showJob: (jobId) => set((state) => ({ ...initialState, batchId: state.batchId, jobId, status: 'running' })),
  showBatch: (batchId) => set({ ...initialState, batchId }),
  setJobId: (id) => set({ jobId: id }),
  setStatus: (status) => set({ status }),
  setConfig: (config) => set({ config }),
  updateProgress: (p) =>
    set((state) => ({
      totalMessages: p.total_messages !== undefined ? p.total_messages : state.totalMessages,
      transferredCount: p.transferred_count !== undefined ? p.transferred_count : state.transferredCount,
      failedCount: p.failed_count !== undefined ? p.failed_count : state.failedCount,
      skippedCount: p.skipped_count !== undefined ? p.skipped_count : state.skippedCount,
      percent: p.percent !== undefined ? p.percent : state.percent,
      elapsedSeconds: p.elapsed_seconds !== undefined ? p.elapsed_seconds : state.elapsedSeconds,
      estimatedRemainingSeconds: p.estimated_remaining_seconds !== undefined ? p.estimated_remaining_seconds : state.estimatedRemainingSeconds,
      lastError: p.last_error !== undefined ? p.last_error : state.lastError,
      isRateLimited: p.is_rate_limited !== undefined ? p.is_rate_limited : state.isRateLimited,
      isReconnecting: p.is_reconnecting ?? state.isReconnecting,
      rateLimitWaitSeconds: p.rate_limit_wait_seconds !== undefined ? p.rate_limit_wait_seconds : state.rateLimitWaitSeconds,
      remainingCount: p.remaining_count !== undefined ? p.remaining_count : state.remainingCount,
      remainingFrom: p.remaining_from !== undefined ? p.remaining_from : state.remainingFrom,
      mode: p.mode !== undefined ? p.mode : state.mode,
      dailyCapResumeAt: p.daily_cap_resume_at !== undefined ? p.daily_cap_resume_at : state.dailyCapResumeAt,
      alreadyTransferredCount: p.already_transferred_count ?? state.alreadyTransferredCount,
    })),
  setFileProgress: (fileProgress) => set({ fileProgress }),
  addIssue: (issue) =>
    set((state) => ({
      issues: [...state.issues, issue].slice(-MAX_ISSUES),
      issueCount: state.issueCount + 1,
    })),
  reset: () => set(initialState),
}));
