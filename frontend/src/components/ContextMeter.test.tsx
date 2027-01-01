import { act, render, screen, within } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { StoreContext } from '../app/context';
import type { ContextUsage, Session } from '../domain/types';
import { AppStore } from '../stores/app-store';
import { testConfig, testSession } from '../stores/store-test-fixtures';
import { ContextMeter } from './ContextMeter';

let store: AppStore | undefined;
afterEach(() => {
  store?.dispose();
  store = undefined;
});

const reading = (patch: Partial<ContextUsage> = {}): ContextUsage => ({
  usedTokens: 35_200,
  inputLimit: 160_000,
  cachedInputTokens: 412_000,
  estimated: true,
  autoCompactAt: 144_000,
  ...patch,
});

function renderMeter(session: Partial<Session>) {
  store = new AppStore(testConfig);
  store.sessions.value = [testSession({ activeModel: 'opus', ...session })];
  store.activeSessionId.value = 's1';
  store.draftActive.value = false;
  render(
    <StoreContext.Provider value={store}>
      <ContextMeter />
    </StoreContext.Provider>,
  );
  return store;
}

const meter = () => screen.getByRole('button', { name: /^Context window:/ });

describe('context meter', () => {
  it('shows a ring filled with the share of the window, and hides without a reading', () => {
    const app = renderMeter({ contextUsage: reading() });
    expect(meter()).toHaveAccessibleName(
      'Context window: 22% used, 35.2k of 160k tokens (estimated)',
    );
    expect(meter().textContent).toBe('');
    expect(meter().querySelector('.context-ring-fill')).not.toBeNull();
    expect(meter()).toHaveAttribute('data-tone', 'calm');

    act(() => app.sessionStore.patch('s1', { contextUsage: reading({ usedTokens: 148_800 }) }));
    expect(meter()).toHaveAccessibleName(/93% used/);
    expect(meter()).toHaveAttribute('data-tone', 'hot');

    act(() => app.sessionStore.patch('s1', { contextUsage: null }));
    expect(screen.queryByRole('button', { name: /^Context window:/ })).toBeNull();
  });

  it('opens a card with the figures, the auto-compaction point and actions', async () => {
    const app = renderMeter({ contextUsage: reading() });
    const compact = vi.spyOn(app.selectionStore, 'compactSession').mockResolvedValue();
    await userEvent.click(meter());
    const card = await screen.findByRole('dialog', { name: 'Context window' });
    expect(meter()).toHaveAttribute('aria-expanded', 'true');
    expect(card).toHaveTextContent('opus · estimated');
    expect(card).toHaveTextContent('In context35.2kFree124.8kWindow160k');
    expect(card).toHaveTextContent('auto-compact 144k');
    expect(card).toHaveTextContent('108.8k left before term-llm compacts automatically.');

    await userEvent.click(within(card).getByRole('button', { name: 'Compact now' }));
    expect(compact).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'Context window' })).toBeNull();

    await userEvent.click(meter());
    await userEvent.click(await screen.findByRole('button', { name: 'Session stats' }));
    expect(app.modal.value).toBe('stats');
    expect(screen.queryByRole('dialog', { name: 'Context window' })).toBeNull();
  });

  it('marks no compaction point when term-llm does not compact this context', async () => {
    renderMeter({ contextUsage: reading({ autoCompactAt: undefined }) });
    await userEvent.click(meter());
    const card = await screen.findByRole('dialog', { name: 'Context window' });
    expect(card).not.toHaveTextContent('auto-compact');
    expect(card.querySelector('.context-popover-note')).toBeNull();
  });

  it('shows an empty ring when the window size is unknown', async () => {
    renderMeter({ contextUsage: reading({ inputLimit: undefined }) });
    expect(meter()).toHaveAccessibleName(
      'Context window: 35.2k tokens, window size unknown (estimated)',
    );
    expect(meter().textContent).toBe('');
    expect(meter().querySelector('.context-ring-track')).not.toBeNull();
    expect(meter().querySelector('.context-ring-fill')).toBeNull();
    await userEvent.click(meter());
    const card = await screen.findByRole('dialog', { name: 'Context window' });
    expect(card).toHaveTextContent('In context35.2k');
    expect(card).toHaveTextContent('WindowUnknown');
    expect(card).toHaveTextContent('The window size for this model is not known.');
  });

  it('waits for the running reply before offering compaction', async () => {
    renderMeter({ contextUsage: reading(), activeRun: true });
    await userEvent.click(meter());
    expect(await screen.findByRole('button', { name: 'Compact now' })).toBeDisabled();
  });
});
