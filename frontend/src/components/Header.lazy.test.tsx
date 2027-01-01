import { act, fireEvent, render, screen } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { StoreContext } from '../app/context';
import { AppStore } from '../stores/app-store';
import { testConfig, testSession } from '../stores/store-test-fixtures';
import { RuntimePicker } from './RuntimePicker';

const chunk = vi.hoisted(() => {
  let resolve!: () => void;
  const ready = new Promise<void>((done) => {
    resolve = done;
  });
  return { ready, resolve, requested: vi.fn() };
});
vi.mock('./RuntimeSettings', async (importOriginal) => {
  chunk.requested();
  await chunk.ready;
  return importOriginal();
});

it('loads the runtime panel when the chip is first used and reuses it on later opens', async () => {
  const store = new AppStore(testConfig);
  store.sessions.value = [testSession()];
  store.activeSessionId.value = 's1';
  store.draftActive.value = false;
  const panel = () => screen.queryByRole('dialog', { name: 'Runtime settings' });
  try {
    render(
      <StoreContext.Provider value={store}>
        <RuntimePicker />
      </StoreContext.Provider>,
    );
    const chip = screen.getByRole('button', { name: /^Runtime settings:/ });
    await act(async () => {});
    expect(chunk.requested).not.toHaveBeenCalled();

    // Reaching for the chip starts the download before the click.
    await userEvent.hover(chip);
    await vi.waitFor(() => expect(chunk.requested).toHaveBeenCalledOnce());

    // The chip still toggles while the panel downloads.
    await userEvent.click(chip);
    expect(chip).toHaveAttribute('aria-expanded', 'true');
    await userEvent.click(chip);
    expect(chip).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(chip);
    expect(panel()).toBeNull();
    await act(async () => chunk.resolve());
    await vi.waitFor(() => expect(panel()).toBeVisible());
    expect(panel()!.contains(document.activeElement)).toBe(true);

    fireEvent(panel()!, new Event('cancel', { cancelable: true }));
    expect(panel()).toBeNull();
    expect(chip).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(chip);
    expect(panel()).toBeVisible();
    expect(chunk.requested).toHaveBeenCalledOnce();
  } finally {
    chunk.resolve();
    store.dispose();
  }
});
