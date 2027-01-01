import { useState } from 'preact/hooks';
import type { ProviderRequest } from '../api/provider-settings';
import { errorMessage } from '../domain/text';

export type RunProviderRequest = (request: ProviderRequest) => Promise<void>;

export function useProviderRequest(onRequest: RunProviderRequest) {
  const [busy, setBusy] = useState<ProviderRequest['op'] | null>(null);
  const [error, setError] = useState('');
  const run = async (request: ProviderRequest) => {
    if (busy) return false;
    setBusy(request.op);
    setError('');
    try {
      await onRequest(request);
      return true;
    } catch (cause) {
      setError(errorMessage(cause));
      return false;
    } finally {
      setBusy(null);
    }
  };
  return { busy, error, run, clearError: () => setError('') };
}
