import type { APIClient } from './client';

export interface ProviderSetting {
  id: string;
  display_name?: string;
  type: string;
  api_key: boolean;
  configured: boolean;
  sign_in: boolean;
  sign_out: boolean;
  shared_login?: string;
  removable: boolean;
  custom: boolean;
  sign_in_url?: string;
  sign_in_code?: string;
  sign_in_reply: boolean;
  error?: string;
}

export interface ProviderChoice {
  id: string;
  type: string;
  ready: boolean;
  custom: boolean;
  api_key: boolean;
  sign_in: boolean;
  install_url?: string;
}

export interface ProviderSettingsStatus {
  providers: ProviderSetting[];
  choices: ProviderChoice[];
}

export interface ProviderLimit {
  name: string;
  /** Unrounded, clamped to 0..100. */
  used_percent: number;
  detail?: string;
  /** Unix seconds. */
  resets_at?: number;
  /** Provider limit name or ID, shared by its windows. */
  group?: string;
  label?: string;
  duration_minutes?: number;
  /** Set only when the provider's flag is unambiguous for this window. */
  limit_reached?: boolean;
  /** A shared limit is reached but the provider didn't identify which window. */
  group_reached?: boolean;
}

export interface ProviderAccount {
  name?: string;
  limits: ProviderLimit[];
  /** Unix seconds when the limits were measured; absent if the lookup failed. */
  snapshot_at?: number;
}

export type ProviderRequest =
  | { op: 'read' }
  | { op: 'add'; type: string; provider: string; api_key?: string; config?: string }
  | {
      op: 'edit';
      provider: string;
      name: string;
      api_key?: string;
      config?: string;
      revision?: string;
    }
  | { op: 'sign_in' | 'cancel_sign_in' | 'remove'; provider: string }
  | { op: 'reply_sign_in'; provider: string; code: string };

const runsProviderCommand = new Set<ProviderRequest['op']>(['add', 'sign_in', 'remove']);

export const requestProviderSettings = (api: APIClient, request: ProviderRequest) =>
  api.post<ProviderSettingsStatus>('/admin/providers', request, {
    policy: 'mutation',
    timeoutMs: runsProviderCommand.has(request.op) ? 100_000 : undefined,
  });

export const requestProviderConfig = (api: APIClient, provider: string) =>
  api.post<{ config: string; revision: string }>(
    '/admin/providers',
    { op: 'read_config', provider },
    { policy: 'mutation' },
  );

export const requestProviderAccount = (api: APIClient, provider: string) =>
  api.post<ProviderAccount>(
    '/admin/providers',
    { op: 'read_account', provider },
    { policy: 'mutation', timeoutMs: 60_000 },
  );
