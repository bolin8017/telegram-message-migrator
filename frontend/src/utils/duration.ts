import i18n from 'i18next';
import { joinSentences } from '../i18n/sentences';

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
  const total = Math.round(totalSeconds / 60);
  if (total < 1) return i18n.t('duration.underMinute');
  const hours = Math.floor(total / 60);
  const minutes = total % 60;
  if (hours === 0) return i18n.t('duration.minutes', { count: minutes });
  if (hours < 24) {
    return minutes === 0
      ? i18n.t('duration.hours', { count: hours })
      : i18n.t('duration.hoursMinutes', { hours, minutes });
  }
  const days = i18n.t('duration.days', { count: Math.floor(hours / 24) });
  return hours % 24 === 0 ? days : i18n.t('duration.daysHours', { days, hours: hours % 24 });
}

/** How long *count* messages take: a wait of a day after each full day's worth, and the sending time of the rest. */
export function transferSeconds(count: number, dailyCap: number, secondsPerMessage: number): number {
  const fullDays = Math.floor(Math.max(count - 1, 0) / dailyCap);
  return fullDays * DAY + (count - fullDays * dailyCap) * secondsPerMessage;
}

/** An instant in the reader's own time zone: "Sat, Jan 16, 08:00 PM". */
export function formatLocalTime(isoInstant: string): string {
  return new Date(isoInstant).toLocaleString(i18n.language, {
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
  const number = (value: number) => value.toLocaleString(i18n.language);
  const count = pace.max_messages != null ? Math.min(total, pace.max_messages) : total;
  const limited = count < total;
  const limit = number(count);
  const perMessage = pace.seconds_per_message[mode];
  // Copy speed depends on file sizes (the server's figure is for text only), and
  // the count itself may be a lower bound when the estimate stopped reading early.
  const isLowerBound = mode === 'copy' || (totalIsLowerBound && !limited);
  const sentences = limited ? [i18n.t('duration.jobLimit', { limit })] : [];
  const seconds = transferSeconds(count, pace.daily_cap, perMessage);
  const isShort = Math.round(seconds / 60) < 1;
  let duration;
  if (!isShort) {
    duration = i18n.t(isLowerBound ? 'duration.atLeast' : 'duration.about', { duration: formatDuration(seconds) });
  } else {
    // "At least under a minute" would be nonsense.
    duration = isLowerBound ? i18n.t('duration.about', { duration: formatDuration(60) }) : formatDuration(seconds);
  }
  if (count <= pace.daily_cap) {
    sentences.push(i18n.t(limited ? 'duration.firstTake' : 'duration.takes', { limit, duration }));
  } else {
    const cap = number(pace.daily_cap);
    sentences.push(
      i18n.t(limited ? 'duration.dailyCapFirst' : 'duration.dailyCap', { cap, limit, duration }),
      i18n.t('duration.byItself'),
    );
    if (pace.session_days != null) sentences.push(i18n.t('duration.visit', { count: pace.session_days }));
  }
  return joinSentences(...sentences);
}
