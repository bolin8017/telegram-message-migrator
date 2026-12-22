import { apiFetch } from './client';
import type { TransferPace } from '../utils/duration';
import type {
  AccountKey,
  TransferHistory,
  TransferBatchCreate,
  TransferJobCreate,
  TransferQueue,
  TransferStatusResponse,
  UnsentMessages,
} from '../types/api';

export async function createJob(config: TransferJobCreate) {
  return apiFetch<{ job_id: string }>('/api/transfer/jobs', {
    method: 'POST',
    body: JSON.stringify(config),
  });
}

/** Transfer several chats one after another. */
export async function createBatch(batch: TransferBatchCreate) {
  return apiFetch<{ batch_id: string }>('/api/transfer/batches', {
    method: 'POST',
    body: JSON.stringify(batch),
  });
}

export async function getQueue() {
  return apiFetch<TransferQueue>('/api/transfer/queue');
}

/** Stop the chat in hand and leave out the ones after it. */
export async function cancelQueue() {
  return apiFetch<{ status: string }>('/api/transfer/queue/cancel', { method: 'POST' });
}

/** Take a chat that is still waiting out of the queue. */
export async function removeFromQueue(jobId: string) {
  return apiFetch<{ status: string }>(`/api/transfer/queue/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
}

export async function pauseJob() {
  return apiFetch<{ status: string }>('/api/transfer/jobs/pause', { method: 'POST' });
}

export async function resumeJob() {
  return apiFetch<{ status: string }>('/api/transfer/jobs/resume', { method: 'POST' });
}

export async function cancelJob() {
  return apiFetch<{ status: string }>('/api/transfer/jobs/cancel', { method: 'POST' });
}

/** What a request started: one job, or a batch of them. */
export type Started = { job_id: string; batch_id?: undefined } | { batch_id: string; job_id?: undefined };

/** Start a job (or batch) that a server restart cut short again, with its settings. */
export async function continueInterruptedJob(jobId: string) {
  return apiFetch<Started>(`/api/transfer/interrupted/${encodeURIComponent(jobId)}/continue`, {
    method: 'POST',
  });
}

export async function discardInterruptedJob(jobId: string) {
  return apiFetch<{ status: string }>(`/api/transfer/interrupted/${encodeURIComponent(jobId)}/discard`, {
    method: 'POST',
  });
}

export async function getHistory(page: number) {
  return apiFetch<TransferHistory>(`/api/transfer/history?page=${page}`);
}

/** The messages a job could not send, and why. */
export async function getUnsentMessages(jobId: string) {
  return apiFetch<UnsentMessages>(`/api/transfer/history/${encodeURIComponent(jobId)}/unsent`);
}

/** Run an earlier transfer again; it sends what is new and what could not be sent then. */
export async function repeatTransfer(jobId: string, wholeBatch: boolean) {
  return apiFetch<Started>(`/api/transfer/history/${encodeURIComponent(jobId)}/repeat?whole_batch=${wholeBatch}`, {
    method: 'POST',
  });
}

export function exportUrl(jobId: string): string {
  return `/api/transfer/history/${encodeURIComponent(jobId)}/export?fmt=csv`;
}

export async function getTransferStatus() {
  return apiFetch<TransferStatusResponse>('/api/transfer/status');
}

export async function estimateCount(
  sourceChatId: number,
  sourceAccount: AccountKey = 'account_a',
  dateFrom?: string,
  dateTo?: string,
) {
  const qs = new URLSearchParams({
    source_chat_id: String(sourceChatId),
    source_account: sourceAccount,
  });
  if (dateFrom) qs.set('date_from', dateFrom);
  if (dateTo) qs.set('date_to', dateTo);
  return apiFetch<{ count: number; total?: number; capped?: boolean; pace?: TransferPace; error?: string }>(
    `/api/transfer/estimate-count?${qs}`,
  );
}
