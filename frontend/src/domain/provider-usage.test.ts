import { describe, expect, it } from 'vitest';
import type { ProviderLimit } from '../api/provider-settings';
import { providerUsage } from './provider-usage';

const now = Date.parse('2026-11-22T02:31:00Z');
const snapshot = now / 1000;
const week = 7 * 1440;

function limit(
  name: string,
  used: number,
  duration: number,
  elapsedFraction: number,
  extra: Partial<ProviderLimit> = {},
): ProviderLimit {
  return {
    name,
    group: name,
    used_percent: used,
    duration_minutes: duration,
    resets_at: snapshot + duration * 60 * (1 - elapsedFraction),
    ...extra,
  };
}

const read = (limits: ProviderLimit[], at = now, snapshot_at: number | undefined = snapshot) =>
  providerUsage({ limits, snapshot_at }, at);
const keyName = (...limits: ProviderLimit[]) => read(limits).key?.limit.name;

const surplus = limit('surplus', 39, week, 0.6);
const overrun = limit('overrun', 75, week, 0.6);
const short = limit('short', 95, 300, 0.5);

describe('key limit', () => {
  it('ranks reached, overrun, nearly exhausted, then surplus', () => {
    const reached = limit('reached', 100, 300, 0.5);
    expect(keyName(surplus, short, overrun, reached)).toBe('reached');
    expect(keyName(surplus, short, overrun)).toBe('overrun');
    expect(keyName(surplus, short)).toBe('short');
    expect(keyName(limit('unforecastable', 80, 300, 0.1), surplus)).toBe('surplus');
  });

  it('honours an explicit reached flag below 100%', () => {
    const flagged = limit('flagged', 40, week, 0.5, { limit_reached: true });
    expect(read([overrun, flagged]).key).toMatchObject({
      limit: flagged,
      forecast: 'Limit reached',
      tone: 'stop',
    });
  });

  it('prefers the reached limit that blocks for longest', () => {
    expect(keyName(limit('5h', 100, 300, 0.5), limit('week', 100, week, 0.5))).toBe('week');
  });

  it('prefers the overrun that happens first, not the largest one', () => {
    // Runs out in about 1.6 days, against 6.4 days for the steeper monthly one.
    const soon = limit('soon', 75, week, 0.7);
    const later = limit('later', 70, 30 * 1440, 0.5);
    expect(keyName(later, soon)).toBe('soon');
  });

  it('prefers the smallest surplus', () => {
    expect(keyName(surplus, limit('tighter', 45, week, 0.6))).toBe('tighter');
  });

  it('ignores a nearly exhausted short window that is below even pace', () => {
    expect(keyName(limit('ending', 92, 300, 0.98), surplus)).toBe('surplus');
  });

  it('ranks a nearly exhausted window whose length is unknown above a surplus', () => {
    const monthly = { name: 'monthly', label: 'Monthly', used_percent: 93 };
    expect(keyName(surplus, monthly)).toBe('monthly');
  });

  it('falls back to the most used window, comparing unrounded values', () => {
    expect(keyName(limit('a', 41.2, 300, 0.5), limit('b', 41.4, 300, 0.5))).toBe('b');
  });

  it('skips expired windows, and has no key when nothing is active', () => {
    const expired = limit('expired', 100, 300, 1);
    expect(keyName(expired, surplus)).toBe('surplus');
    const usage = read([expired]);
    expect(usage.key).toBeUndefined();
    expect(usage.groups[0].windows[0]).toMatchObject({ expired: true, used: 100, tone: 'quiet' });
    expect(usage.groups[0].windows[0].forecast).toBeUndefined();
    expect(read([])).toEqual({ key: undefined, groups: [], stale: false });
  });
});

describe('forecasts', () => {
  it.each([
    [surplus, '35% left at reset', 'good'],
    [overrun, 'Runs out 1d 10h early', 'warn'],
    [limit('new', 20, week, 0.1), 'Too early', 'quiet'],
    [short, undefined, 'warn'],
    [limit('below pace', 12, 300, 0.5), undefined, 'good'],
    [limit('nearly over', 92, 300, 0.98), undefined, 'good'],
    [limit('above pace', 60, 300, 0.5), undefined, 'quiet'],
    [limit('unknown pace', 12, 300, 0.5, { duration_minutes: undefined }), undefined, 'quiet'],
  ] as const)('describes %#', (window, forecast, tone) => {
    const key = read([window]).key;
    expect(key?.forecast).toBe(forecast);
    expect(key?.tone).toBe(tone);
    expect(key?.resetAt).toBe((window.resets_at ?? 0) * 1000);
  });

  it('drops forecasts once the snapshot is more than 15 minutes old', () => {
    const fresh = read([overrun], now + 15 * 60_000);
    expect(fresh.stale).toBe(false);
    expect(fresh.key?.forecast).toBe('Runs out 1d 10h early');
    const stale = read([surplus, overrun], now + 15 * 60_000 + 1);
    expect(stale.stale).toBe(true);
    expect(stale.key).toMatchObject({ limit: overrun, tone: 'quiet' });
    expect(stale.key?.forecast).toBeUndefined();
  });

  it('does not call a stale short window good', () => {
    expect(read([limit('5h', 12, 300, 0.5)], now + 16 * 60_000).key?.tone).toBe('quiet');
  });

  it('does not infer timing without a snapshot time', () => {
    const usage = providerUsage({ limits: [overrun] }, now);
    expect(usage.stale).toBe(false);
    expect(usage.key?.pacePercent).toBeUndefined();
    expect(usage.key?.forecast).toBeUndefined();
  });
});

describe('groups and labels', () => {
  it('groups by the reported group, longest window first', () => {
    const { groups } = read([
      limit('Codex · 5 hour window', 10, 300, 0.5, { group: 'Codex' }),
      limit('Spark', 10, 300, 0.5),
      limit('Codex · 1 week window', 10, week, 0.5, { group: 'Codex' }),
    ]);
    expect(groups.map(({ name, windows }) => [name, windows.map((w) => w.shortLabel)])).toEqual([
      ['Codex', ['1w', '5h']],
      ['Spark', ['5h']],
    ]);
  });

  it('uses the whole name when no group is reported', () => {
    const { groups } = read([{ name: 'Current week · all models', used_percent: 10 }]);
    expect(groups).toMatchObject([
      { name: 'Current week · all models', windows: [{ label: 'Window', shortLabel: 'Window' }] },
    ]);
  });

  it.each([
    ['1 week window', week, '1 week', '1w'],
    ['5 hour window', 300, '5 hours', '5h'],
    [undefined, 1440, '1 day', '1d'],
    [undefined, 90, '90 minutes', '90m'],
    ['Usage window', 300, '5 hours', '5h'],
    ['Usage window', undefined, 'Window', 'Window'],
    ['Weekly', undefined, 'Weekly', '1w'],
    ['Daily', undefined, 'Daily', '1d'],
    ['Monthly window', undefined, 'Monthly', '1mo'],
    ['Monthly', 31 * 1440, 'Monthly', '1mo'],
    ['Billing cycle', 30 * 1440 + 7, 'Billing cycle', '30d'],
    ['Billing cycle', undefined, 'Billing cycle', 'Billing cycle'],
  ])('labels %s lasting %s minutes', (label, duration_minutes, want, shortLabel) => {
    const { key } = read([{ name: 'x', used_percent: 1, label, duration_minutes }]);
    expect(key).toMatchObject({ label: want, shortLabel });
  });
});
