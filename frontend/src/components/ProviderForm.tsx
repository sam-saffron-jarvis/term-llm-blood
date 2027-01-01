import type { ComponentChildren } from 'preact';
import { useEffect, useRef } from 'preact/hooks';
import { Icon } from './Icon';

export interface ProviderCredentials {
  api_key?: string;
  config?: string;
}

export function ProviderPanel({
  title,
  error,
  onBack,
  children,
}: {
  title: string;
  error: string;
  onBack: () => void;
  children: ComponentChildren;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const target =
      panel.current?.querySelector<HTMLElement>('.provider-steps :is(input, button, a)') ??
      panel.current?.querySelector('button');
    target?.focus();
    if (target instanceof HTMLInputElement) target.select();
  }, []);
  return (
    <div ref={panel}>
      <div class="provider-add-header">
        <button class="icon-btn" type="button" aria-label="Back" onClick={onBack}>
          <Icon name="chevron-left" />
        </button>
        <h3>{title}</h3>
      </div>
      {children}
      {error && (
        <p class="settings-save-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}

export function ProviderKeyField({
  value,
  saved,
  onInput,
}: {
  value: string;
  saved?: boolean;
  onInput: (value: string) => void;
}) {
  return (
    <label class="provider-step">
      <span class="settings-label">API key</span>
      <input
        type="password"
        value={value}
        placeholder={saved ? '••••••••' : undefined}
        autoComplete="off"
        onInput={(event) => onInput(event.currentTarget.value)}
      />
    </label>
  );
}

export function ProviderConfigField({
  value,
  onInput,
}: {
  value: string;
  onInput: (value: string) => void;
}) {
  return (
    <label class="provider-step">
      <span class="settings-label">Config</span>
      <textarea
        value={value}
        rows={Math.min(Math.max(value.split('\n').length, 10), 20)}
        autoCapitalize="none"
        autoComplete="off"
        spellcheck={false}
        onInput={(event) => onInput(event.currentTarget.value)}
      />
    </label>
  );
}
