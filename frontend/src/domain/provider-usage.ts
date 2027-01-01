import type { ProviderAccount, ProviderLimit } from '../api/provider-settings';
import { usageMinute, usagePercent, usageWindowLabel, usageWindowTiming } from './usage-projection';

const staleAfter = 15 * usageMinute;
const nearlyExhausted = 90;
const unitMinutes = { month: 30 * 1440, week: 7 * 1440, day: 1440, hour: 60, minute: 1 };

export interface ProviderReading {
  limit: ProviderLimit;
  label: string;
  shortLabel: string;
  used: number;
  pacePercent?: number;
  /** Unix milliseconds. */
  resetAt?: number;
  expired?: boolean;
  forecast?: string;
  tone: 'good' | 'warn' | 'stop' | 'quiet';
}

export interface ProviderUsageGroup {
  name: string;
  windows: ProviderReading[];
  reached: boolean;
}

export interface ProviderUsage {
  /** The limit most likely to interrupt work; absent when every window has expired. */
  key?: ProviderReading;
  groups: ProviderUsageGroup[];
  stale: boolean;
}

interface RankedReading {
  reading: ProviderReading;
  minutes: number;
  /** Lower priorities come first, then higher scores. */
  priority: number;
  score: number;
}

/** Labels such as "Monthly" can be all a provider reports about a window's length. */
function labelledLength(label: string) {
  const [, count = '1', unit] =
    /^(?:(\d+) )?(month|week|day|hour|minute)(?:s|ly)?$/i.exec(label.replace(/^daily$/i, 'day')) ??
    [];
  if (!unit) return;
  return { count: Number(count), unit: unit.toLowerCase() as keyof typeof unitMinutes };
}

function windowLength(limit: ProviderLimit) {
  const duration = limit.duration_minutes ?? 0;
  const generic = /^(usage )?window$/i.test(limit.label?.trim() ?? '');
  const label = usageWindowLabel({
    label: generic ? undefined : limit.label,
    duration_minutes: duration,
    used_percent: 0,
  });
  const labelled = labelledLength(label);
  const minutes =
    duration > 0 ? duration : labelled ? labelled.count * unitMinutes[labelled.unit] : 0;
  return { label, minutes, shortLabel: shortLabel(label, minutes, labelled?.unit === 'month') };
}

function shortLabel(label: string, minutes: number, monthly: boolean) {
  if (monthly) return `${Math.max(1, Math.round(minutes / unitMinutes.month))}mo`;
  if (minutes <= 0) return label;
  if (minutes % unitMinutes.week === 0) return `${minutes / unitMinutes.week}w`;
  // Billing cycles need not be a whole number of days.
  if (minutes >= unitMinutes.day) return `${Math.round(minutes / unitMinutes.day)}d`;
  return minutes % 60 === 0 ? `${minutes / 60}h` : `${minutes}m`;
}

function rankedReading(
  limit: ProviderLimit,
  snapshotAt: number | undefined,
  now: number,
  stale: boolean,
): RankedReading {
  const { label, minutes, shortLabel } = windowLength(limit);
  const window = {
    duration_minutes: limit.duration_minutes ?? 0,
    used_percent: limit.used_percent,
    limit_reached: limit.limit_reached,
    resets_at: limit.resets_at === undefined ? undefined : limit.resets_at * 1000,
  };
  const { resetAt, expired, pacePercent, projectedPercent, forecast } = usageWindowTiming(
    window,
    snapshotAt,
    now,
    stale,
  );
  const used = usagePercent(window) ?? 0;
  const reading: ProviderReading = {
    limit,
    label,
    shortLabel,
    used,
    pacePercent,
    resetAt,
    expired,
    forecast: forecast?.kind === 'left' ? `${forecast.text} at reset` : forecast?.text,
    tone: 'quiet',
  };
  const ranked = (tone: ProviderReading['tone'], priority: number, score: number) => ({
    reading: { ...reading, tone },
    minutes,
    priority,
    score,
  });

  if (expired || stale) return ranked('quiet', 4, used);
  // The limit that blocks work for longest matters most.
  if (used === 100 || limit.limit_reached) return ranked('stop', 0, resetAt ?? 0);
  if (projectedPercent !== undefined) {
    if (projectedPercent <= 100) return ranked('good', 3, projectedPercent);
    const duration = window.duration_minutes * usageMinute;
    const runsOutAt = (resetAt ?? 0) - duration * (1 - 100 / projectedPercent);
    return ranked('warn', 1, -runsOutAt);
  }
  if (used >= nearlyExhausted && (pacePercent === undefined || used >= pacePercent))
    return ranked('warn', 2, used);
  // Short windows get no forecast, but being below even pace is still good news.
  const belowPace = minutes < unitMinutes.week && pacePercent !== undefined && used < pacePercent;
  return ranked(belowPace ? 'good' : 'quiet', 4, used);
}

export function providerUsage(account: ProviderAccount, now: number): ProviderUsage {
  const snapshotAt = account.snapshot_at ? account.snapshot_at * 1000 : undefined;
  const stale = snapshotAt !== undefined && now - snapshotAt > staleAfter;
  const ranked = account.limits.map((limit) => rankedReading(limit, snapshotAt, now, stale));

  // Groups keep the provider's order; only the windows inside them are sorted.
  const groups = new Map(
    account.limits.map((limit) => [groupName(limit), [] as ProviderReading[]]),
  );
  for (const { reading } of [...ranked].sort((a, b) => b.minutes - a.minutes))
    groups.get(groupName(reading.limit))?.push(reading);

  const [key] = ranked
    .filter(({ reading }) => !reading.expired)
    .sort(
      (a, b) => a.priority - b.priority || b.score - a.score || b.reading.used - a.reading.used,
    );
  return {
    key: key?.reading,
    groups: [...groups].map(([name, windows]) => ({
      name,
      windows,
      // Never attribute a shared flag to a particular window. Retire it at
      // the first reset, or when an individual meter already explains it.
      reached:
        !stale &&
        windows.some((w) => w.limit.group_reached) &&
        !windows.some((w) => w.expired || w.tone === 'stop'),
    })),
    stale,
  };
}

function groupName(limit: ProviderLimit) {
  return limit.group?.trim() || limit.name.trim() || 'Limit';
}
