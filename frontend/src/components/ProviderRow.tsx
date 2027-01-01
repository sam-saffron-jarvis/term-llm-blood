import { useEffect, useId, useRef } from 'preact/hooks';
import type { ProviderAccount, ProviderSetting } from '../api/provider-settings';
import { providerUsage } from '../domain/provider-usage';
import { Icon } from './Icon';
import { ProviderMenu, type ProviderAction } from './ProviderMenu';
import { ProviderSignIn } from './ProviderSignIn';
import { ProviderLimits, ProviderUsageButton } from './ProviderUsage';
import { useProviderRequest, type RunProviderRequest } from './useProviderRequest';

export function ProviderRow({
  provider,
  account,
  now = Date.now(),
  showLimits = false,
  onToggleLimits,
  focused,
  onRequest,
  onEdit,
}: {
  provider: ProviderSetting;
  account?: ProviderAccount;
  now?: number;
  showLimits?: boolean;
  onToggleLimits?: () => void;
  focused?: boolean;
  onRequest: RunProviderRequest;
  onEdit?: () => void;
}) {
  const { id, type, configured, sign_in: signsIn, sign_out: signsOut, sign_in_url: url } = provider;
  const name = provider.display_name || id;
  const limitsId = useId();
  const usage = account?.limits.length ? providerUsage(account, now) : undefined;
  const edit = useRef<HTMLButtonElement>(null);
  const { busy, error, run } = useProviderRequest(onRequest);
  useEffect(() => {
    if (focused) edit.current?.focus();
  }, [focused]);
  const signIn = () => void run({ op: 'sign_in', provider: id });
  const remove = () => {
    if (
      confirm(
        signsOut
          ? `Sign out of ${name} on this server?${provider.shared_login ? ` This also signs out the ${provider.shared_login} command.` : ''}`
          : `Remove ${name}${id === type ? '' : ' and its settings'}?`,
      )
    )
      void run({ op: 'remove', provider: id });
  };
  const actions: ProviderAction[] = [];
  if (configured && signsIn) actions.push({ label: 'Sign in again', icon: 'redo', run: signIn });
  if (provider.removable)
    actions.push(
      signsOut
        ? { label: 'Sign out', icon: 'logout', run: remove }
        : { label: 'Remove', icon: 'trash', run: remove },
    );
  const problem = error || (!busy && provider.error);
  return (
    <li class="provider-setting">
      <div class="provider-setting-row">
        <span class="provider-setting-name">
          {onEdit ? (
            <button
              ref={edit}
              class="provider-setting-edit"
              type="button"
              aria-label={`Edit ${name}`}
              disabled={Boolean(busy)}
              onClick={onEdit}
            >
              {name}
            </button>
          ) : (
            <span class="settings-label">{name}</span>
          )}
          {type !== name && !provider.custom && <span class="provider-setting-type">{type}</span>}
          {account?.name && (
            <span class="provider-setting-type provider-setting-account" title={account.name}>
              {account.name}
            </span>
          )}
        </span>
        {usage && onToggleLimits && (
          <ProviderUsageButton
            name={name}
            usage={usage}
            now={now}
            controls={limitsId}
            open={showLimits}
            onToggle={onToggleLimits}
          />
        )}
        <span class="provider-setting-actions">
          {busy === 'remove' && (
            <span class="provider-setting-status">{signsOut ? 'Signing out…' : 'Removing…'}</span>
          )}
          {!configured && provider.api_key && (
            <button class="btn" type="button" aria-label={`Add ${name} key`} onClick={onEdit}>
              Add key
            </button>
          )}
          {!configured && signsIn && !url && (
            <button
              class="btn"
              type="button"
              aria-label={`Sign in to ${name}`}
              disabled={Boolean(busy)}
              onClick={signIn}
            >
              {busy === 'sign_in' ? 'Starting…' : 'Sign in'}
            </button>
          )}
          {url || provider.error ? (
            <button
              class="icon-btn"
              type="button"
              aria-label={`Cancel ${name} sign-in`}
              onClick={() => void run({ op: 'cancel_sign_in', provider: id })}
            >
              <Icon name="close" />
            </button>
          ) : (
            actions.length > 0 && (
              <ProviderMenu name={name} actions={actions} disabled={Boolean(busy)} />
            )
          )}
        </span>
      </div>
      {showLimits && usage && <ProviderLimits id={limitsId} name={name} usage={usage} now={now} />}
      {url && (
        <ProviderSignIn
          type={type}
          url={url}
          code={provider.sign_in_code}
          onReply={
            provider.sign_in_reply
              ? (reply) => run({ op: 'reply_sign_in', provider: id, code: reply })
              : undefined
          }
          key={url}
        />
      )}
      {problem && (
        <p class="settings-save-error" role="alert">
          {problem}
        </p>
      )}
    </li>
  );
}
