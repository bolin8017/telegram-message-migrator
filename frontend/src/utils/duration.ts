/** How fast a transfer runs, as reported by the server with the message estimate. */
export interface TransferPace {
  daily_cap: number;
  /** Hosted mode: days without a visit after which the session, and its job, ends. */
  session_days: number | null;
  /** Hosted mode: one job transfers at most this many messages. */
  max_messages: number | null;
  seconds_per_message: { forward: number; copy: number };
}

const DAY = 86400;

/** "under a minute", "40 min", "2 h 15 min", "3 days", "1 day 5 h". */
export function formatDuration(totalSeconds: number): string {
  const minutes = Math.round(totalSeconds / 60);
  if (minutes < 1) return 'under a minute';
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours === 0) return `${rest} min`;
  if (hours < 24) return rest === 0 ? `${hours} h` : `${hours} h ${rest} min`;
  const days = Math.floor(hours / 24);
  const dayText = days === 1 ? '1 day' : `${days} days`;
  return hours % 24 === 0 ? dayText : `${dayText} ${hours % 24} h`;
}

/** An instant in the reader's own time zone: "Sat, Jan 16, 08:00 PM". */
export function formatLocalTime(isoInstant: string): string {
  return new Date(isoInstant).toLocaleString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/**
 * What to tell the user about how long a transfer of *count* messages takes.
 *
 * Past the daily cap the job waits for a new 24-hour window after each full
 * day's worth, so the time is those waits plus the sending time of the last
 * batch.
 *
 * Where the instance limits a job, the estimate covers what one job
 * transfers, and says so. *totalIsLowerBound*: the message estimate was cut
 * short, so the real job is at least this long.
 */
export function describeTransferDuration(
  total: number,
  mode: 'forward' | 'copy',
  pace: TransferPace,
  totalIsLowerBound = false,
): string {
  if (total <= 0) return '';
  const count = pace.max_messages != null ? Math.min(total, pace.max_messages) : total;
  const limited = count < total;
  const limit = limited
    ? `One job transfers at most ${count.toLocaleString()} messages; the rest needs another job afterwards. `
    : '';
  const perMessage = pace.seconds_per_message[mode];
  // Copy speed depends on file sizes (the server's figure is for text only), and
  // the count itself may be a lower bound when the estimate stopped reading early.
  const qualifier = mode === 'copy' || (totalIsLowerBound && !limited) ? 'at least' : 'about';
  if (count <= pace.daily_cap) {
    const what = limited ? `The first ${count.toLocaleString()} take` : 'Takes';
    return `${limit}${what} ${qualifier} ${formatDuration(count * perMessage)} at the current rate limits.`;
  }
  const fullDays = Math.floor((count - 1) / pace.daily_cap);
  const lastBatch = count - fullDays * pace.daily_cap;
  const duration = formatDuration(fullDays * DAY + lastBatch * perMessage);
  const what = limited ? `the first ${count.toLocaleString()} take` : 'this takes';
  const visit =
    pace.session_days != null ? ` The job ends if you do not open this site for ${pace.session_days} days.` : '';
  return (
    `${limit}At most ${pace.daily_cap.toLocaleString()} messages are sent per day, so ${what} ${qualifier} ${duration}. ` +
    'The job waits for each new day and continues by itself. ' +
    `After a server restart it waits for you to continue it from this page.${visit}`
  );
}
