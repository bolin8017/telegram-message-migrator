import { describe, it, expect } from 'vitest';
import { describeTransferDuration, formatDuration, formatLocalTime, type TransferPace } from '../../src/utils/duration';

const PACE: TransferPace = { daily_cap: 1500, session_days: null, seconds_per_message: { forward: 4.5, copy: 4.95 } };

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

  it('says nothing for an empty job', () => {
    expect(describeTransferDuration(0, 'forward', PACE)).toBe('');
  });
});
