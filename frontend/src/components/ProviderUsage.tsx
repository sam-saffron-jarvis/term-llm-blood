import type { ProviderReading, ProviderUsage } from '../domain/provider-usage';
import { formatUsageDuration } from '../domain/usage-projection';
import { Icon } from './Icon';

export function ProviderUsageLegend({
  allExpanded,
  onToggle,
}: {
  allExpanded: boolean;
  onToggle: () => void;
}) {
  return (
    <div class="provider-usage-legend">
      <span>Used</span>
      <span title="Share of the window elapsed when usage was measured">Even pace</span>
      <button type="button" onClick={onToggle}>
        {allExpanded ? 'Collapse all' : 'Expand all'}
      </button>
    </div>
  );
}

function usedText(used: number) {
  // Round for legibility, without presenting a partial reading as empty or exhausted.
  if (used > 0 && used < 0.5) return '<1%';
  if (used < 100 && used >= 99.5) return '>99%';
  return `${Math.round(used)}%`;
}

function readingText({ used, pacePercent }: ProviderReading) {
  const pace = pacePercent === undefined ? '' : `, ${Math.round(pacePercent)}% of window elapsed`;
  return `${usedText(used)} used${pace}`;
}

function UsageMeter({ reading }: { reading: ProviderReading }) {
  const text = readingText(reading);
  return (
    <span class="provider-meter" role="img" aria-label={text} title={text}>
      <span class="provider-meter-track">
        <span class="provider-meter-fill" style={{ width: `${reading.used}%` }} />
        {reading.pacePercent !== undefined && (
          <span class="provider-meter-pace" style={{ left: `${reading.pacePercent}%` }} />
        )}
      </span>
      <span class="provider-meter-used">{usedText(reading.used)}</span>
    </span>
  );
}

function outcome(reading: ProviderReading) {
  return reading.forecast ?? (reading.tone === 'warn' ? 'Near limit' : undefined);
}

function resetText(resetAt: number, now: number) {
  return `Resets in ${formatUsageDuration(resetAt - now)}`;
}

function summary({ key, groups, stale }: ProviderUsage, now: number) {
  const shared = groups.find((group) => group.reached);
  if (shared && key?.tone !== 'stop') {
    return { text: `${shared.name} · Limit reached`, tone: 'stop' };
  }
  if (!key) return { text: 'Reset passed' };

  const group = key.limit.group || key.limit.name;
  const period = key.shortLabel === 'Window' ? '' : key.shortLabel;
  const scope = [group.replace(/^Current week · /, ''), period].filter(Boolean).join(' · ');
  const reset =
    key.tone === 'stop' && key.used === 100 && key.resetAt
      ? resetText(key.resetAt, now)
      : undefined;
  const status = stale ? 'Stale snapshot' : (reset ?? outcome(key) ?? 'No forecast');
  const text = [group, key.label, readingText(key), reset && 'Limit reached', status]
    .filter(Boolean)
    .join(', ');
  return { text, tone: key.tone, reading: key, scope, status };
}

export function ProviderUsageButton({
  name,
  usage,
  now,
  controls,
  open,
  onToggle,
}: {
  name: string;
  usage: ProviderUsage;
  now: number;
  controls: string;
  open: boolean;
  onToggle: () => void;
}) {
  const count = usage.groups.reduce((n, group) => n + group.windows.length, 0);
  const countLabel = `${count} ${count === 1 ? 'limit' : 'limits'}`;
  const { text, tone, reading, scope, status } = summary(usage, now);
  const label = open ? `${usage.stale ? 'Stale snapshot · ' : ''}${countLabel}` : text;
  return (
    <button
      class="provider-usage"
      type="button"
      data-tone={open ? undefined : tone}
      aria-expanded={open}
      aria-controls={open ? controls : undefined}
      aria-label={`${name} usage, ${label}`}
      onClick={onToggle}
    >
      {!open && reading ? (
        <>
          <span class="provider-usage-scope">{scope}</span>
          <UsageMeter reading={reading} />
          <span class="provider-forecast">{status}</span>
        </>
      ) : (
        <span class="provider-forecast">{label}</span>
      )}
      <Icon name={open ? 'chevron-up' : 'chevron-down'} />
    </button>
  );
}

export function ProviderLimits({
  name,
  id,
  usage,
  now,
}: {
  name: string;
  id: string;
  usage: ProviderUsage;
  now: number;
}) {
  return (
    <ul class="provider-limits" id={id} aria-label={`${name} limits`}>
      {usage.groups.map(({ name: group, windows, reached }) => (
        <li key={group}>
          <h4 data-tone={reached ? 'stop' : undefined}>
            {reached ? `${group} · Limit reached` : group}
          </h4>
          {windows.map((reading, index) => (
            <div class="provider-window" data-tone={reading.tone} key={index}>
              <span>{reading.label}</span>
              {reading.expired ? (
                <span class="provider-limit-detail">Reset passed</span>
              ) : (
                <>
                  <UsageMeter reading={reading} />
                  <span class="provider-reset">
                    {reading.resetAt ? resetText(reading.resetAt, now) : 'No reset time'}
                  </span>
                  {outcome(reading) && <span class="provider-forecast">{outcome(reading)}</span>}
                  {reading.limit.detail && (
                    <span class="provider-limit-detail">{reading.limit.detail}</span>
                  )}
                </>
              )}
            </div>
          ))}
        </li>
      ))}
    </ul>
  );
}
