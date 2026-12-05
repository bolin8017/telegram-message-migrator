import { describe, it, expect, beforeAll, afterAll } from 'vitest';
import { endOfLocalDay, startOfLocalDay } from '../../src/utils/localDay';

const originalTz = process.env.TZ;

describe('local day boundaries', () => {
  beforeAll(() => {
    process.env.TZ = 'Asia/Taipei'; // UTC+8, no daylight saving time
  });
  afterAll(() => {
    process.env.TZ = originalTz;
  });

  it('a picked day starts at local midnight, which is the previous afternoon in UTC', () => {
    expect(startOfLocalDay(new Date(2026, 11, 1))).toBe('2026-11-30T16:00:00.000Z');
  });

  it('a picked day ends one millisecond before the next local midnight', () => {
    expect(endOfLocalDay(new Date(2026, 11, 1))).toBe('2026-12-01T15:59:59.999Z');
  });

  it('ignores the time of day carried by the picked Date', () => {
    expect(startOfLocalDay(new Date(2026, 11, 1, 18, 30))).toBe('2026-11-30T16:00:00.000Z');
  });
});
