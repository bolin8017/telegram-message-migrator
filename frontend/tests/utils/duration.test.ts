import { describe, it, expect } from 'vitest';
import { describeTransferDuration, formatDuration, formatLocalTime, type TransferPace } from '../../src/utils/duration';

const PACE: TransferPace = {
  daily_cap: 1500,
  session_days: null,
  max_messages: null,
  seconds_per_message: { forward: 4.5, copy: 4.95 },
};

describe('formatDuration', () => {
  it.each([
    [20, 'under a minute'],
    [40 * 60, '40 min'],
    [2 * 3600, '2 h'],
    [2 * 3600 + 15 * 60, '2 h 15 min'],
    [86400, '1 day'],
    [86400 + 5 * 3600 + 20 * 60, '1 day 5 h'],
    [33 * 86400, '33 days'],
  ])('%d seconds reads as %s', (seconds, text) => {
    expect(formatDuration(seconds)).toBe(text);
  });
});

describe('formatLocalTime', () => {
  it('shows the day and the time of an instant', () => {
    // Noon UTC is the 16th in every time zone from UTC-11 to UTC+11.
    expect(formatLocalTime('2027-01-16T12:00:00+00:00')).toMatch(/16.*\d{1,2}:00/);
  });
});

describe('describeTransferDuration', () => {
  it('gives the sending time for a job within the daily cap', () => {
    expect(describeTransferDuration(1200, 'forward', PACE)).toBe('Takes about 1 h 30 min at the current rate limits.');
  });

  it('calls a copy estimate a lower bound', () => {
    expect(describeTransferDuration(100, 'copy', PACE)).toMatch(/^Takes at least 8 min/);
  });

  it.each([
    [5, 'forward', 'Takes under a minute at the current rate limits.'],
    [5, 'copy', 'Takes about 1 min at the current rate limits.'],
  ] as const)('makes sense for %d messages in %s mode', (count, mode, text) => {
    expect(describeTransferDuration(count, mode, PACE)).toBe(text);
  });

  it('counts one wait, not two days, for a job just over the cap', () => {
    expect(describeTransferDuration(1501, 'forward', PACE)).toContain('so this takes about 1 day.');
  });

  it('adds the waits for each new day to the last batch', () => {
    // 3 full days of waiting, then 1,300 messages at 4.5 s (1 h 38 min).
    const text = describeTransferDuration(5800, 'forward', PACE);

    expect(text).toContain('At most 1,500 messages are sent per day, so this takes about 3 days 1 h.');
    expect(text).toContain('continues by itself');
    expect(text).toMatch(/After a server restart it waits for you to continue it from this page\.$/);
  });

  it('warns a hosted user that the job ends with an unused session', () => {
    const text = describeTransferDuration(50000, 'forward', { ...PACE, session_days: 7 });

    expect(text).toMatch(/continue it from this page\. The job ends if you do not open this site for 7 days\.$/);
  });

  it('estimates only what one job transfers when the instance limits a job', () => {
    // 200,000 messages, but a job stops at 50,000: 33 days of waiting plus the last 500 messages.
    const text = describeTransferDuration(200000, 'forward', { ...PACE, max_messages: 50000 });

    expect(text).toMatch(/^One job transfers at most 50,000 messages; the rest needs another job afterwards\. /);
    expect(text).toContain('so the first 50,000 take about 33 days.');
    expect(text).not.toContain('133 days');
  });

  it('does not mention the limit for a job within it', () => {
    const text = describeTransferDuration(1200, 'forward', { ...PACE, max_messages: 50000 });

    expect(text).toBe('Takes about 1 h 30 min at the current rate limits.');
  });

  it('calls the time a lower bound when the message count is one', () => {
    expect(describeTransferDuration(1200, 'forward', PACE, true)).toMatch(/^Takes at least 1 h 30 min/);
  });

  it('says nothing for an empty job', () => {
    expect(describeTransferDuration(0, 'forward', PACE)).toBe('');
  });
});
