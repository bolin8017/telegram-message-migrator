import i18n from 'i18next';

/**
 * Dates the user picks are calendar days in their own time zone. The API takes
 * instants, so a day becomes the instants at which it starts and ends locally.
 */

/** The browser's IANA time zone, e.g. "Asia/Taipei". */
export function userTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

/** ISO instant of the first millisecond of *day* in local time. */
export function startOfLocalDay(day: Date): string {
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), 0, 0, 0, 0).toISOString();
}

/** ISO instant of the last millisecond of *day* in local time. */
export function endOfLocalDay(day: Date): string {
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), 23, 59, 59, 999).toISOString();
}

/** How an instant from the functions above is shown back to the user. */
export function formatLocalDay(isoInstant: string): string {
  return new Date(isoInstant).toLocaleDateString(i18n.language, { year: 'numeric', month: 'short', day: 'numeric' });
}
