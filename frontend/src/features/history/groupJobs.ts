import type { HistoryJob } from '../../types/api';

/** Jobs that ran as one batch, together; a job of its own is a group of one. The order stays. */
export function groupJobs(jobs: HistoryJob[]): HistoryJob[][] {
  const groups: HistoryJob[][] = [];
  for (const job of jobs) {
    const last = groups[groups.length - 1];
    if (last && job.batch_id !== null && last[0]!.batch_id === job.batch_id) last.push(job);
    else groups.push([job]);
  }
  return groups;
}

/** Where a message is, for the Telegram apps. Only channels and supergroups have such links. */
export function messageLink(chatId: number, messageId: number): string | null {
  const id = String(chatId);
  return id.startsWith('-100') && id.length > 4 ? `https://t.me/c/${id.slice(4).replace(/^0+/, '')}/${messageId}` : null;
}
