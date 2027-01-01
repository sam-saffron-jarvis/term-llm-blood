import { useCallback, useEffect, useRef, useState } from 'preact/hooks';
import {
  requestProviderSettings,
  type ProviderRequest,
  type ProviderSettingsStatus,
} from '../api/provider-settings';
import { useStore } from '../app/context';
import { errorMessage } from '../domain/text';
import { usageMinute } from '../domain/usage-projection';
import { AddProvider } from './AddProvider';
import { EditProvider } from './EditProvider';
import { Icon } from './Icon';
import { ProviderRow } from './ProviderRow';
import { ProviderUsageLegend } from './ProviderUsage';
import { useProviderAccounts } from './useProviderAccounts';

const signInPollMS = 2000;

type Screen = { at: 'list'; from?: string } | { at: 'add' } | { at: 'edit'; id: string };

const addingRow = '';

const focusOnMount = (element: HTMLElement | null) => element?.focus();

export function ProviderSettings() {
  const store = useStore();
  const [status, setStatus] = useState<ProviderSettingsStatus | null>(null);
  const [screen, setScreen] = useState<Screen>({ at: 'list' });
  const [error, setError] = useState('');
  const providers = status?.providers ?? [];
  const { accounts, refresh } = useProviderAccounts(providers);
  // Keep the server's alphabetical display-name order within each group.
  const metered = providers.filter(({ id }) => accounts[id]?.limits.length);
  const unmetered = providers.filter(({ id }) => !accounts[id]?.limits.length);
  // Apply Expand all to late account responses as well as the rows already on screen.
  const [expandAll, setExpandAll] = useState(false);
  const [overrides, setOverrides] = useState(new Map<string, boolean>());
  const expanded = (id: string) => overrides.get(id) ?? expandAll;
  const allExpanded = metered.every(({ id }) => expanded(id));
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!metered.length) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), usageMinute);
    return () => window.clearInterval(timer);
  }, [metered.length]);

  // A focus refresh or poll may arrive after a newer read or a successful mutation.
  const readVersion = useRef(0);
  const request = useCallback(
    async (body: ProviderRequest) => {
      const read = body.op === 'read' ? ++readVersion.current : null;
      const next = await requestProviderSettings(store.api, body).catch((cause) => {
        if (read !== null && read !== readVersion.current) return null;
        throw cause;
      });
      if (!next || (read !== null && read !== readVersion.current)) return;
      if (read === null) readVersion.current++;
      setStatus(next);
      setError('');
      if (body.op === 'edit' && body.api_key) refresh(body.provider);
    },
    [store, refresh],
  );
  const reload = useCallback(() => request({ op: 'read' }).catch(() => undefined), [request]);
  useEffect(() => {
    request({ op: 'read' }).catch((cause) => setError(errorMessage(cause)));
    window.addEventListener('focus', reload);
    return () => {
      window.removeEventListener('focus', reload);
      void store.endpoints.providers().then(
        (data) => store.runtime.applyProviders(data),
        () => undefined,
      );
    };
  }, [reload, request, store]);
  const pending = status?.providers.some(({ sign_in_url: url }) => url);
  useEffect(() => {
    if (!pending) return;
    let current = true;
    let timer: number;
    const schedule = () => {
      timer = window.setTimeout(
        () => void reload().then(() => current && schedule()),
        signInPollMS,
      );
    };
    schedule();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [pending, reload]);
  const closeAdd = useCallback(() => setScreen({ at: 'list', from: addingRow }), []);
  const from = screen.at === 'list' ? screen.from : undefined;
  const edited =
    screen.at === 'edit' ? status?.providers.find(({ id }) => id === screen.id) : undefined;
  return (
    <div class="settings-panel-body">
      {error && (
        <p class="settings-save-error" role="alert">
          {error}
        </p>
      )}
      {status && screen.at === 'add' && (
        <AddProvider status={status} onRequest={request} onClose={closeAdd} />
      )}
      {edited && (
        <EditProvider
          provider={edited}
          onRequest={request}
          onClose={() =>
            setScreen((current) => (current === screen ? { at: 'list', from: edited.id } : current))
          }
        />
      )}
      {status && screen.at !== 'add' && !edited && (
        <>
          {metered.length > 0 && (
            <ProviderUsageLegend
              allExpanded={allExpanded}
              onToggle={() => {
                setExpandAll(!allExpanded);
                setOverrides(new Map());
              }}
            />
          )}
          <ul class="provider-settings">
            {metered.concat(unmetered).map((provider) => (
              <ProviderRow
                provider={provider}
                account={accounts[provider.id]}
                now={now}
                showLimits={expanded(provider.id)}
                onToggleLimits={() =>
                  setOverrides(new Map(overrides).set(provider.id, !expanded(provider.id)))
                }
                focused={from === provider.id}
                onRequest={request}
                onEdit={() => setScreen({ at: 'edit', id: provider.id })}
                key={provider.id}
              />
            ))}
          </ul>
          {status.choices.length > 0 && (
            <button
              ref={from === addingRow ? focusOnMount : undefined}
              class="btn provider-add"
              type="button"
              onClick={() => setScreen({ at: 'add' })}
            >
              <Icon name="add" />
              Add provider
            </button>
          )}
          {status.choices.length === 0 && status.providers.length === 0 && (
            <p class="settings-help">No providers are available.</p>
          )}
        </>
      )}
    </div>
  );
}
