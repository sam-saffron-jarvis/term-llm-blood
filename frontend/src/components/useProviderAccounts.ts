import { useCallback, useEffect, useRef, useState } from 'preact/hooks';
import {
  requestProviderAccount,
  type ProviderAccount,
  type ProviderSetting,
} from '../api/provider-settings';
import { useStore } from '../app/context';

export function useProviderAccounts(providers: ProviderSetting[]) {
  const store = useStore();
  const requests = useRef(new Map<string, symbol>());
  const [accounts, setAccounts] = useState<Record<string, ProviderAccount>>({});
  const [round, setRound] = useState(0);
  const ready = providers
    .filter(({ configured, custom, sign_in_url: url }) => configured && !custom && !url)
    .map(({ id }) => id)
    .join('\n');
  useEffect(() => {
    const ids = ready ? ready.split('\n') : [];
    for (const id of requests.current.keys()) if (!ids.includes(id)) requests.current.delete(id);
    setAccounts((known) =>
      Object.fromEntries(Object.entries(known).filter(([id]) => requests.current.has(id))),
    );
    for (const id of ids) {
      if (requests.current.has(id)) continue;
      const request = Symbol(id);
      requests.current.set(id, request);
      requestProviderAccount(store.api, id).then(
        (account) => {
          if (requests.current.get(id) === request)
            setAccounts((known) => ({ ...known, [id]: account }));
        },
        () => undefined,
      );
    }
  }, [ready, round, store]);
  useEffect(() => () => requests.current.clear(), []);
  const refresh = useCallback((id: string) => {
    requests.current.delete(id);
    setRound((value) => value + 1);
  }, []);
  return { accounts, refresh };
}
