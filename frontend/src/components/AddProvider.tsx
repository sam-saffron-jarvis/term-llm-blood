import { useLayoutEffect, useState } from 'preact/hooks';
import type { ProviderChoice, ProviderSettingsStatus } from '../api/provider-settings';
import { groupProviderChoices, isSubscription } from '../domain/provider-choices';
import { Icon } from './Icon';
import {
  ProviderConfigField,
  ProviderKeyField,
  ProviderPanel,
  type ProviderCredentials,
} from './ProviderForm';
import { ProviderRow } from './ProviderRow';
import { useProviderRequest, type RunProviderRequest } from './useProviderRequest';

const customTemplate = `{
  "type": "openai_compatible",
  "base_url": "",
  "api_key": "",
  "model": ""
}`;

function ProviderSteps({
  choice,
  busy,
  onAdd,
}: {
  choice: ProviderChoice;
  busy: boolean;
  onAdd: (id: string, credentials: ProviderCredentials) => void;
}) {
  const [name, setName] = useState(choice.id);
  const [key, setKey] = useState('');
  const [config, setConfig] = useState(customTemplate);
  if (choice.install_url)
    return (
      <div class="provider-steps">
        <a
          class="btn primary"
          href={choice.install_url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Install ${choice.type}`}
        >
          Install
          <Icon name="arrow-up-right" />
        </a>
      </div>
    );
  const needsSteps = !choice.ready || name !== choice.id;
  const needsKey = needsSteps && choice.api_key;
  const complete = Boolean(name && (!needsKey || key.trim()));
  return (
    <form
      class="provider-steps"
      onSubmit={(event) => {
        event.preventDefault();
        if (!complete) return;
        if (choice.custom) onAdd(name, { config });
        else onAdd(name, needsKey ? { api_key: key.trim() } : {});
      }}
    >
      <label class="provider-step">
        <span class="settings-label">Name</span>
        <input
          type="text"
          value={name}
          autoComplete="off"
          autoCapitalize="none"
          spellcheck={false}
          onInput={(event) => setName(event.currentTarget.value.toLowerCase().replace(/\s+/g, '-'))}
        />
      </label>
      {needsKey && <ProviderKeyField value={key} onInput={setKey} />}
      {choice.custom && <ProviderConfigField value={config} onInput={setConfig} />}
      <button class="btn primary" type="submit" disabled={busy || !complete}>
        {needsSteps && choice.sign_in ? (busy ? 'Starting…' : 'Sign in') : busy ? 'Adding…' : 'Add'}
      </button>
    </form>
  );
}

function CredentialKind({
  choices,
  selected,
  disabled,
  onSelect,
}: {
  choices: ProviderChoice[];
  selected: ProviderChoice;
  disabled: boolean;
  onSelect: (choice: ProviderChoice) => void;
}) {
  return (
    <div class="provider-credential-kind" role="radiogroup" aria-label="Credentials">
      {choices.map((choice) => (
        <label key={choice.type}>
          <input
            type="radio"
            name="provider-credential-kind"
            checked={choice === selected}
            disabled={disabled}
            onChange={() => onSelect(choice)}
          />
          {isSubscription(choice) ? 'Subscription' : 'API key'}
        </label>
      ))}
    </div>
  );
}

export function AddProvider({
  status,
  onRequest,
  onClose,
}: {
  status: ProviderSettingsStatus;
  onRequest: RunProviderRequest;
  onClose: () => void;
}) {
  const [type, setType] = useState('');
  const [adding, setAdding] = useState('');
  const { busy, error, run, clearError } = useProviderRequest(onRequest);
  const pending = status.providers.find(({ id }) => id === adding);
  const groups = groupProviderChoices(status.choices);
  const choice = status.choices.find((candidate) => candidate.type === type);
  const group = choice && groups.find(({ choices }) => choices.includes(choice));
  const done = pending ? pending.configured : groups.length === 0;
  useLayoutEffect(() => {
    if (done) onClose();
  }, [done, onClose]);
  const add = (chosen: ProviderChoice, id: string, credentials: ProviderCredentials) =>
    void run({ op: 'add', type: chosen.type, provider: id, ...credentials }).then(
      (added) => added && setAdding(id),
    );
  const select = (next: string) => {
    clearError();
    setType(next);
  };
  if (done) return null;
  if (pending)
    return (
      <ul class="provider-settings">
        <ProviderRow provider={pending} onRequest={onRequest} />
      </ul>
    );
  return (
    <ProviderPanel
      title={group?.name ?? 'Add provider'}
      error={error}
      onBack={() => (group ? select('') : onClose())}
      key={group?.name ?? ''}
    >
      {group && group.choices.length > 1 && choice && (
        <CredentialKind
          choices={group.choices}
          selected={choice}
          disabled={Boolean(busy)}
          onSelect={(next) => select(next.type)}
        />
      )}
      {choice ? (
        <ProviderSteps
          key={`${choice.type} ${choice.install_url ?? ''}`}
          choice={choice}
          busy={Boolean(busy)}
          onAdd={(id, credentials) => add(choice, id, credentials)}
        />
      ) : (
        <ul class="provider-settings">
          {groups.map(({ name, choices: [first] }) => (
            <li class="provider-setting" key={name}>
              <button class="provider-choice" type="button" onClick={() => select(first.type)}>
                {name}
                <Icon name="chevron-right" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </ProviderPanel>
  );
}
