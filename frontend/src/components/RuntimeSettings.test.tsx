import { act, fireEvent, render, screen, within } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { APIError } from '../api/client';
import { StoreContext } from '../app/context';
import { AppStore } from '../stores/app-store';
import { extensionHost } from '../stores/extension-host';
import { extensionRuntime } from '../stores/extension-runtime';
import { testConfig, testSession } from '../stores/store-test-fixtures';
import { RuntimePicker, RuntimeSettings } from './RuntimePicker';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

let store: AppStore | undefined;

beforeEach(async () => {
  localStorage.clear();
  document.body.innerHTML = '<div id="root"></div><div id="extension-mount"></div>';
  extensionRuntime.loaded.value = ['picker-a', 'picker-b'];
  extensionRuntime.errors.value = [];
  extensionRuntime.safeMode.value = false;
  await RuntimeSettings.preload();
});

afterEach(() => {
  store?.dispose();
  store = undefined;
  extensionRuntime.loaded.value = [];
  extensionRuntime.errors.value = [];
  extensionRuntime.safeMode.value = false;
});

function setup() {
  store = new AppStore(testConfig);
  store.providers.value = [
    { id: 'openai', name: 'OpenAI', is_default: true, default_model: 'gpt-5', models: ['gpt-5'] },
    { id: 'chatgpt', name: 'ChatGPT', type: 'chatgpt', default_model: 'sol', models: ['sol'] },
  ];
  store.runtime.modelCatalogs.value = {
    openai: [{ id: 'gpt-5', name: 'GPT-5', provider: 'openai', efforts: ['low', 'high'] }],
  };
  store.models.value = store.runtime.modelCatalogs.value.openai;
  store.selectedProvider.value = 'openai';
  store.selectedModel.value = 'gpt-5';
  render(
    <StoreContext.Provider value={store}>
      <RuntimePicker />
    </StoreContext.Provider>,
  );
  return store;
}

async function openPopover() {
  const trigger = screen.getByRole('button', { name: /^Runtime settings:/ });
  await userEvent.click(trigger);
  const dialog = await screen.findByRole('dialog', { name: 'Runtime settings' });
  return { trigger, dialog: dialog as HTMLDialogElement };
}

function closePopover() {
  fireEvent(
    screen.getByRole('dialog', { name: 'Runtime settings' }),
    new Event('cancel', { cancelable: true }),
  );
}

const nativeMenu = () => screen.queryByRole('radiogroup', { name: 'Model' });

describe('RuntimeSettings extension picker slot', () => {
  it('replaces the native menu and keeps focus and dismissal', async () => {
    const s = setup();
    const ui = extensionHost(s, 'picker-a');
    expect(() => ui.runtime.registerPicker(null as never)).toThrow(TypeError);

    const disposeRender = vi.fn();
    ui.runtime.registerPicker(({ element }) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = 'Fast Preset';
      element.append(btn);
      return disposeRender;
    });

    const { trigger, dialog } = await openPopover();

    expect(screen.getByRole('button', { name: 'Fast Preset' })).toBeVisible();
    expect(nativeMenu()).not.toBeInTheDocument();
    expect(screen.queryByRole('slider')).not.toBeInTheDocument();
    expect(dialog.querySelector('.runtime-panel')).toHaveFocus();

    closePopover();
    expect(disposeRender).toHaveBeenCalledOnce();
    expect(screen.queryByRole('dialog', { name: 'Runtime settings' })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('respects safe mode and failed-activation gates like HeaderExtensions', async () => {
    const s = setup();
    extensionHost(s, 'failed-ext').runtime.registerPicker(({ element }) => {
      element.textContent = 'Unloaded picker';
    });

    // Unloaded extension is ignored -> native controls render.
    await openPopover();
    expect(nativeMenu()).toBeVisible();
    expect(screen.queryByText('Unloaded picker')).not.toBeInTheDocument();
    closePopover();

    // Ready extension renders, then safe mode turns on while open -> falls back to native.
    const cleanup = vi.fn();
    extensionHost(s, 'picker-a').runtime.registerPicker(({ element }) => {
      element.textContent = 'Ready picker';
      return cleanup;
    });
    const { dialog } = await openPopover();
    expect(screen.getByText('Ready picker')).toBeVisible();

    act(() => {
      extensionRuntime.safeMode.value = true;
    });
    expect(cleanup).toHaveBeenCalledOnce();
    expect(screen.queryByText('Ready picker')).not.toBeInTheDocument();
    expect(nativeMenu()).toBeVisible();
    expect(dialog).toBeInTheDocument();
  });

  it('uses last registration at open, falls back to native on disposal/throw/empty render, and allows synchronous placeholders', async () => {
    const s = setup();
    const uiA = extensionHost(s, 'picker-a');
    const uiB = extensionHost(s, 'picker-b');

    uiA.runtime.registerPicker(({ element }) => {
      element.textContent = 'Picker A';
    });
    const disposeB = uiB.runtime.registerPicker(({ element }) => {
      const box = document.createElement('div');
      box.textContent = 'Loading presets…';
      element.append(box);
      return () => {
        throw new Error('cleanup boom');
      };
    });

    // Last registration (B) wins at open; synchronous placeholder stays mounted.
    await openPopover();
    expect(screen.getByText('Loading presets…')).toBeVisible();
    expect(screen.queryByText('Picker A')).not.toBeInTheDocument();

    // A later registration added while open does not hijack the open popover.
    const disposeC = uiA.runtime.registerPicker(({ element }) => {
      element.textContent = 'Picker C';
    });
    expect(screen.getByText('Loading presets…')).toBeVisible();

    // Disposing the open registration (B) falls back to native and isolates cleanup errors.
    act(() => {
      disposeB();
    });
    expect(nativeMenu()).toBeVisible();
    expect(extensionRuntime.errors.value).toContain('picker-b: Error: cleanup boom');
    closePopover();

    // Next open picks up Picker C (last registration at open).
    await openPopover();
    expect(screen.getByText('Picker C')).toBeVisible();
    closePopover();
    disposeC();

    // Empty synchronous render cleans up and falls back to native.
    const emptyCleanup = vi.fn();
    const disposeEmpty = uiA.runtime.registerPicker(() => emptyCleanup);
    await openPopover();
    expect(emptyCleanup).toHaveBeenCalledOnce();
    expect(nativeMenu()).toBeVisible();
    closePopover();
    disposeEmpty();

    // Synchronous throw clears partial DOM, reports error, and falls back to native.
    const disposeThrow = uiA.runtime.registerPicker(({ element }) => {
      element.textContent = 'Half drawn';
      throw new Error('render boom');
    });
    await openPopover();
    expect(screen.queryByText('Half drawn')).not.toBeInTheDocument();
    expect(nativeMenu()).toBeVisible();
    expect(extensionRuntime.errors.value).toContain('picker-a: Error: render boom');
    closePopover();
    disposeThrow();

    // Synchronous showDefault() cleans up and falls back to native immediately.
    const syncDefaultCleanup = vi.fn();
    const disposeSyncDefault = uiA.runtime.registerPicker(({ element, showDefault }) => {
      element.textContent = 'Ignored';
      showDefault();
      return syncDefaultCleanup;
    });
    await openPopover();
    expect(syncDefaultCleanup).toHaveBeenCalledOnce();
    expect(screen.queryByText('Ignored')).not.toBeInTheDocument();
    expect(nativeMenu()).toBeVisible();
    closePopover();
    disposeSyncDefault();
  });

  it('applies showDefault for this opening only and does not cancel an initiated set() on close', async () => {
    const s = setup();
    const gate = deferred<Record<string, unknown>>();
    s.endpoints.models = vi.fn(() => gate.promise);

    const ui = extensionHost(s, 'picker-a');
    let pendingSet: Promise<unknown> | undefined;
    const cleanup = vi.fn();

    ui.runtime.registerPicker(({ element, showDefault }) => {
      const fullBtn = document.createElement('button');
      fullBtn.type = 'button';
      fullBtn.textContent = 'Full picker';
      fullBtn.onclick = () => showDefault();

      const pickBtn = document.createElement('button');
      pickBtn.type = 'button';
      pickBtn.textContent = 'Pick Sol';
      pickBtn.onclick = () => {
        pendingSet = ui.runtime.set({ provider: 'chatgpt', model: 'sol', effort: 'high' });
      };

      element.append(fullBtn, pickBtn);
      return cleanup;
    });

    // showDefault switches to native for this opening only.
    const { dialog } = await openPopover();
    await userEvent.click(screen.getByRole('button', { name: 'Full picker' }));
    expect(cleanup).toHaveBeenCalledTimes(1);
    expect(nativeMenu()).toBeVisible();
    expect(dialog.contains(document.activeElement)).toBe(true);
    closePopover();

    // Reopening mounts the custom picker again.
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: 'Pick Sol' }));
    expect(pendingSet).toBeDefined();

    // Closing the popover before discovery resolves must not cancel the initiated set().
    closePopover();
    expect(screen.queryByRole('dialog', { name: 'Runtime settings' })).not.toBeInTheDocument();

    gate.resolve({
      data: [{ id: 'sol', name: 'Sol', provider: 'chatgpt', efforts: ['low', 'high'] }],
    });
    await expect(pendingSet).resolves.toMatchObject({
      provider: 'chatgpt',
      model: 'sol',
      effort: 'high',
    });
    expect(screen.getByRole('button', { name: /^Runtime settings:/ })).toHaveTextContent('Sol');
  });

  it('requires both press and release outside the dialog to dismiss on backdrop click', async () => {
    setup();
    const { trigger, dialog } = await openPopover();
    vi.spyOn(dialog, 'getBoundingClientRect').mockReturnValue({
      left: 100,
      top: 60,
      right: 460,
      bottom: 320,
      width: 360,
      height: 260,
      x: 100,
      y: 60,
      toJSON: () => ({}),
    });

    const inside = screen.getByRole('slider');

    // 1. Drag from child inside -> release outside: must NOT close.
    fireEvent.pointerDown(inside, { pointerId: 1, button: 0, clientX: 200, clientY: 120 });
    fireEvent.pointerUp(dialog, { pointerId: 1, button: 0, clientX: 10, clientY: 10 });
    fireEvent.click(dialog, { clientX: 10, clientY: 10 });
    expect(screen.getByRole('dialog', { name: 'Runtime settings' })).toBeInTheDocument();

    // 2. Drag from dialog padding inside -> release outside: must NOT close.
    fireEvent.pointerDown(dialog, { pointerId: 2, button: 0, clientX: 105, clientY: 65 });
    fireEvent.pointerUp(dialog, { pointerId: 2, button: 0, clientX: 10, clientY: 10 });
    fireEvent.click(dialog, { clientX: 10, clientY: 10 });
    expect(screen.getByRole('dialog', { name: 'Runtime settings' })).toBeInTheDocument();

    // 3. Press outside -> drag and release inside dialog: must NOT close.
    fireEvent.pointerDown(dialog, { pointerId: 3, button: 0, clientX: 10, clientY: 10 });
    fireEvent.pointerUp(dialog, { pointerId: 3, button: 0, clientX: 120, clientY: 100 });
    fireEvent.click(dialog, { clientX: 120, clientY: 100 });
    expect(screen.getByRole('dialog', { name: 'Runtime settings' })).toBeInTheDocument();

    // 4. Click inside dialog padding: must NOT close.
    fireEvent.pointerDown(dialog, { pointerId: 4, button: 0, clientX: 105, clientY: 65 });
    fireEvent.pointerUp(dialog, { pointerId: 4, button: 0, clientX: 105, clientY: 65 });
    fireEvent.click(dialog, { clientX: 105, clientY: 65 });
    expect(screen.getByRole('dialog', { name: 'Runtime settings' })).toBeInTheDocument();

    // 5. Press outside -> pointercancel: must NOT close.
    fireEvent.pointerDown(dialog, { pointerId: 5, button: 0, clientX: 10, clientY: 10 });
    fireEvent.pointerCancel(dialog, { pointerId: 5 });
    fireEvent.pointerUp(dialog, { pointerId: 5, button: 0, clientX: 10, clientY: 10 });
    fireEvent.click(dialog, { clientX: 10, clientY: 10 });
    expect(screen.getByRole('dialog', { name: 'Runtime settings' })).toBeInTheDocument();

    // 6. Press outside AND release outside: closes and restores focus to trigger.
    fireEvent.pointerDown(dialog, { pointerId: 6, button: 0, clientX: 10, clientY: 10 });
    fireEvent.pointerUp(dialog, { pointerId: 6, button: 0, clientX: 12, clientY: 12 });
    fireEvent.click(dialog, { clientX: 12, clientY: 12 });
    expect(screen.queryByRole('dialog', { name: 'Runtime settings' })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });
});

describe('RuntimeSettings reasoning mode', () => {
  it('offers Standard and Pro only for models that support them', async () => {
    const s = setup();
    s.runtime.modelCatalogs.value = {
      openai: [
        { id: 'gpt-5', name: 'GPT-5', provider: 'openai' },
        {
          id: 'gpt-5-pro',
          name: 'GPT-5 Pro',
          provider: 'openai',
          reasoning_modes: ['standard', 'pro'],
        },
      ],
    };
    await openPopover();
    expect(screen.queryByRole('button', { name: /^Reasoning mode/ })).toBeNull();

    act(() => s.setPreference('model', 'gpt-5-pro'));
    await userEvent.click(screen.getByRole('button', { name: 'Reasoning mode: Standard' }));
    await userEvent.click(screen.getByRole('radio', { name: 'Pro' }));
    expect(s.selectedReasoningMode.value).toBe('pro');
    expect(localStorage.getItem(s.keys.selectedReasoningMode)).toBe('pro');
  });
});

describe('RuntimeSettings menu', () => {
  const ids = ['one', 'two', 'three', 'four', 'five'];

  it('lists four models, picks them by number and keeps a selected fifth in view', async () => {
    const s = setup();
    s.runtime.modelCatalogs.value = {
      openai: ids.map((id) => ({ id, name: id, provider: 'openai' })),
    };
    s.selectedModel.value = 'one';
    await openPopover();
    const shown = () =>
      within(nativeMenu()!)
        .getAllByRole('radio')
        .map((row) => row.firstChild?.textContent);
    expect(shown()).toEqual(['one', 'two', 'three', 'four']);

    await userEvent.keyboard('3');
    expect(s.selectedModel.value).toBe('three');

    await userEvent.click(screen.getByRole('button', { name: 'More models' }));
    await userEvent.click(screen.getByRole('radio', { name: 'five' }));
    expect(s.selectedModel.value).toBe('five');
    expect(shown()).toEqual(['one', 'two', 'three', 'four', 'five']);
    expect(screen.queryByRole('button', { name: 'More models' })).not.toBeInTheDocument();
    expect(document.querySelector('.runtime-menu')).toHaveFocus();
  });

  it('offers more models only when the provider has more', async () => {
    const s = setup();
    await openPopover();
    expect(screen.queryByRole('button', { name: 'More models' })).not.toBeInTheDocument();
    act(() => {
      s.runtime.modelCatalogs.value = {
        openai: ids.map((id) => ({ id, name: id, provider: 'openai' })),
      };
    });
    await userEvent.click(screen.getByRole('button', { name: 'More models' }));
    const more = within(screen.getByRole('radiogroup', { name: 'More models' }));
    expect(more.queryByRole('radio', { name: 'sol' })).not.toBeInTheDocument();
    expect(more.getAllByRole('radio').at(-1)).toHaveAccessibleName('five');
  });

  it('switches provider from its submenu', async () => {
    const s = setup();
    s.endpoints.models = vi.fn(async () => ({ data: [{ id: 'sol' }, { id: 'luna' }] }));
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: 'Providers' }));
    expect(screen.getByRole('radio', { name: 'OpenAI' })).toBeChecked();
    await userEvent.click(screen.getByRole('radio', { name: 'ChatGPT' }));
    expect(s.selectedProvider.value).toBe('chatgpt');
    expect(await screen.findByRole('radio', { name: 'luna' })).toBeVisible();
    expect(screen.getByRole('radio', { name: 'sol' })).toBeChecked();
    expect(
      screen.getByRole('button', { name: /^Runtime settings: sol, ChatGPT/ }),
    ).toHaveTextContent(/^sol$/);
  });

  it('moves the number keys to the providers while their submenu is open', async () => {
    const s = setup();
    s.endpoints.models = vi.fn(async () => ({ data: [{ id: 'sol' }, { id: 'luna' }] }));
    s.runtime.modelCatalogs.value = {
      openai: ids.map((id) => ({ id, name: id, provider: 'openai' })),
    };
    s.selectedModel.value = 'one';
    s.providers.value = [
      ...s.providers.value,
      ...Array.from({ length: 9 }, (_, index) => ({ id: `p${index}`, name: `p${index}` })),
    ];
    await openPopover();
    const keys = (group: string) =>
      within(screen.getByRole('radiogroup', { name: group }))
        .getAllByRole('radio')
        .map((row) => row.querySelector('.runtime-row-key')?.textContent || '');
    expect(keys('Model')).toEqual(['', '2', '3', '4']);

    await userEvent.click(screen.getByRole('button', { name: 'Providers' }));
    expect(keys('Model')).toEqual(['', '', '', '']);
    expect(keys('Providers')).toEqual(['', '2', '3', '4', '5', '6', '7', '8', '9', '', '']);

    act(() => {
      s.sendPending.value = true;
    });
    expect(keys('Providers').join('')).toBe('');
    await userEvent.keyboard('2');
    expect(s.selectedProvider.value).toBe('openai');
    act(() => {
      s.sendPending.value = false;
    });

    await userEvent.keyboard('2');
    expect(s.selectedProvider.value).toBe('chatgpt');
    expect(screen.queryByRole('group', { name: 'Providers' })).not.toBeInTheDocument();
    await screen.findByRole('radio', { name: 'luna' });
    expect(keys('Model')).toEqual(['', '2']);
    await userEvent.keyboard('2');
    expect(s.selectedModel.value).toBe('luna');
  });

  it('turns MCP servers on and off and opens their settings', async () => {
    const s = setup();
    const server = (name: string, enabled: boolean) => ({
      name,
      configured: true,
      enabled,
      status: enabled ? 'ready' : 'stopped',
      tools: 3,
    });
    s.endpoints.getMCP = vi.fn(async () => ({
      servers: [server('github', false), server('linear', true)],
      enabled: ['linear'],
    })) as never;
    s.endpoints.setMCP = vi.fn(async () => ({
      servers: [server('github', true), server('linear', true)],
      enabled: ['linear', 'github'],
    })) as never;
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: /^MCP servers/ }));
    expect(await screen.findByRole('checkbox', { name: 'Disable linear' })).toBeChecked();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Enable github' }));
    expect(s.endpoints.setMCP).toHaveBeenCalledWith(expect.any(String), ['linear', 'github']);
    expect(await screen.findByRole('checkbox', { name: 'Disable github' })).toBeChecked();
    const keys = () =>
      [...screen.getByRole('group', { name: 'MCP servers' }).querySelectorAll('.runtime-row-key')]
        .map((key) => key.textContent)
        .join();
    expect(keys()).toBe('1,2');
    await userEvent.keyboard('2');
    expect(s.endpoints.setMCP).toHaveBeenLastCalledWith(expect.any(String), ['github']);
    act(() => {
      s.mcp.value = { ...s.mcp.value, loading: true };
    });
    expect(keys()).toBe(',');
    await userEvent.keyboard('1');
    expect(s.endpoints.setMCP).toHaveBeenCalledTimes(2);
    await userEvent.click(screen.getByRole('button', { name: 'Manage MCPs' }));
    expect(nativeMenu()).not.toBeInTheDocument();
    expect(s.modal.value).toBe('mcp');
  });

  it('says when there are no MCP servers', async () => {
    const s = setup();
    s.endpoints.getMCP = vi.fn(async () => ({ servers: [], enabled: [] })) as never;
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: /^MCP servers/ }));
    expect(await screen.findByText('No MCP servers yet')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Manage MCPs' })).toBeVisible();
  });

  it('closes a submenu before the menu', async () => {
    setup();
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: 'Providers' }));
    closePopover();
    expect(screen.queryByRole('group', { name: 'Providers' })).not.toBeInTheDocument();
    expect(nativeMenu()).toBeVisible();
    closePopover();
    expect(nativeMenu()).not.toBeInTheDocument();
  });

  it('opens provider settings, except on linked devices', async () => {
    const s = setup();
    await openPopover();
    await userEvent.click(screen.getByRole('button', { name: 'Providers' }));
    act(() => {
      s.linkedDevicesMode.value = true;
    });
    expect(screen.queryByRole('button', { name: 'Manage providers' })).not.toBeInTheDocument();
    act(() => {
      s.linkedDevicesMode.value = false;
    });
    await userEvent.click(screen.getByRole('button', { name: 'Manage providers' }));
    expect(nativeMenu()).not.toBeInTheDocument();
    expect(s.modal.value).toBe('settings');
    expect(s.settingsTab.value).toBe('providers');
  });
});

it('shows Auto on the button after choosing it in a chat that used another effort', async () => {
  const s = setup();
  const active = { activeProvider: 'openai', activeModel: 'gpt-5', activeEffort: 'high' };
  s.sessions.value = [testSession({ id: 's1', ...active })];
  s.activeSessionId.value = 's1';
  s.draftActive.value = false;
  s.selectedEffort.value = 'high';
  const { trigger } = await openPopover();
  expect(trigger).toHaveAccessibleName(/high effort/);

  const slider = screen.getByRole('slider', { name: 'Reasoning effort' });
  fireEvent.change(slider, { target: { value: '0' } });
  expect(slider).toHaveAttribute('aria-valuetext', 'Auto');
  expect(trigger).not.toHaveAccessibleName(/effort/);

  await userEvent.click(screen.getByRole('radio', { name: /GPT-5/ }));
  expect(trigger).not.toHaveAccessibleName(/effort/);

  s.endpoints.createResponse = vi.fn(async () => {
    throw new APIError('stop', 400);
  });
  s.prompt.value = 'Hi';
  await act(() => s.send());
  const body = vi.mocked(s.endpoints.createResponse).mock.calls[0][0];
  expect(body).toHaveProperty('model_swap');
  expect(body).not.toHaveProperty('reasoning_effort');
});
