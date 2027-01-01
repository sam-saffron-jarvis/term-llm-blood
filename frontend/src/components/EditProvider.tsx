import { useEffect, useState } from 'preact/hooks';
import { requestProviderConfig, type ProviderSetting } from '../api/provider-settings';
import { useStore } from '../app/context';
import { errorMessage } from '../domain/text';
import { ProviderConfigField, ProviderKeyField, ProviderPanel } from './ProviderForm';
import { useProviderRequest, type RunProviderRequest } from './useProviderRequest';

export function EditProvider({
  provider,
  onRequest,
  onClose,
}: {
  provider: ProviderSetting;
  onRequest: RunProviderRequest;
  onClose: () => void;
}) {
  const { id, custom } = provider;
  const store = useStore();
  const [title] = useState(provider.display_name || id);
  const [name, setName] = useState(title);
  const [key, setKey] = useState('');
  const [saved, setSaved] = useState<{ config: string; revision: string } | null>(null);
  const [config, setConfig] = useState('');
  const [loadError, setLoadError] = useState('');
  const { busy, error, run } = useProviderRequest(onRequest);
  useEffect(() => {
    if (!custom) return;
    let current = true;
    requestProviderConfig(store.api, id).then(
      (snapshot) => {
        if (!current) return;
        setSaved(snapshot);
        setConfig(snapshot.config);
      },
      (cause) => current && setLoadError(errorMessage(cause)),
    );
    return () => {
      current = false;
    };
  }, [custom, id, store]);
  const save = async () => {
    const success = await run({
      op: 'edit',
      provider: id,
      name: name.trim(),
      ...(key.trim() && { api_key: key.trim() }),
      ...(saved && config !== saved.config && { config, revision: saved.revision }),
    });
    if (success) onClose();
  };
  return (
    <ProviderPanel title={title} error={error || loadError} onBack={onClose}>
      <form
        class="provider-steps"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <label class="provider-step">
          <span class="settings-label">Name</span>
          <input
            type="text"
            value={name}
            placeholder={id}
            maxLength={64}
            autoComplete="off"
            spellcheck={false}
            onInput={(event) => setName(event.currentTarget.value)}
          />
        </label>
        {provider.api_key && !custom && (
          <ProviderKeyField value={key} saved={provider.configured} onInput={setKey} />
        )}
        {saved && <ProviderConfigField value={config} onInput={setConfig} />}
        <button
          class="btn primary"
          type="submit"
          disabled={Boolean(busy) || (custom && !config.trim())}
        >
          {busy ? 'Saving…' : 'Save'}
        </button>
      </form>
    </ProviderPanel>
  );
}
