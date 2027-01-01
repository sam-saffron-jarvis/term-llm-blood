import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type {
  ProviderAccount,
  ProviderChoice,
  ProviderRequest,
  ProviderSetting,
  ProviderSettingsStatus,
} from '../api/provider-settings';
import { StoreContext } from '../app/context';
import { AppStore } from '../stores/app-store';
import { deferred, testConfig } from '../stores/store-test-fixtures';
import { copyText } from '../platform/clipboard';
import { ProviderSettings } from './ProviderSettings';

vi.mock('../platform/clipboard', () => ({ copyText: vi.fn(async () => undefined) }));

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

const added = (id: string, more: Partial<ProviderSetting> = {}): ProviderSetting => ({
  id,
  type: id,
  api_key: false,
  configured: true,
  sign_in: false,
  sign_out: false,
  removable: true,
  custom: false,
  sign_in_reply: false,
  ...more,
});

const choice = (type: string, more: Partial<ProviderChoice> = {}): ProviderChoice => ({
  id: type,
  type,
  ready: false,
  custom: false,
  api_key: false,
  sign_in: false,
  ...more,
});

function setup(
  initial: ProviderSettingsStatus,
  respond: (request: ProviderRequest, status: ProviderSettingsStatus) => void,
  {
    accounts = {},
    config = '',
  }: { accounts?: Record<string, ProviderAccount>; config?: string } = {},
) {
  const store = new AppStore(testConfig);
  const status = structuredClone(initial);
  const post = vi.fn<(path: string, body: ProviderRequest) => void>();
  vi.spyOn(store.api, 'post').mockImplementation(async (path, body) => {
    const { op, provider } = body as { op: string; provider: string };
    if (op === 'read_account') return (accounts[provider] ?? { limits: [] }) as never;
    if (op === 'read_config') return { config, revision: 'v1' } as never;
    post(path, body as ProviderRequest);
    respond(body as ProviderRequest, status);
    return structuredClone(status) as never;
  });
  vi.spyOn(store.endpoints, 'providers').mockResolvedValue({ data: [{ name: 'openai' }] });
  const { unmount } = render(
    <StoreContext.Provider value={store}>
      <ProviderSettings />
    </StoreContext.Provider>,
  );
  return { store, status, post, unmount };
}

const openAdd = async (type: string) => {
  fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }));
  fireEvent.click(screen.getByRole('button', { name: type }));
};

const chooseAction = async (id: string, action: string) => {
  fireEvent.click(await screen.findByRole('button', { name: `More actions for ${id}` }));
  fireEvent.click(screen.getByRole('menuitem', { name: action }));
};

it('hides Add provider and closes the picker when no choices remain', async () => {
  const { status } = setup(
    {
      providers: [added('openai', { removable: false })],
      choices: [choice('custom', { custom: true })],
    },
    () => undefined,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }));
  expect(screen.getByRole('button', { name: 'custom' })).toBeVisible();

  status.choices = [];
  fireEvent.focus(window);
  expect(await screen.findByText('openai')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Add provider' })).toBeNull();
});

it('shows an empty state when there are neither providers nor choices', async () => {
  setup({ providers: [], choices: [] }, () => undefined);
  expect(await screen.findByText('No providers are available.')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Add provider' })).toBeNull();
});

it('adds a second key for one provider and offers it for chat once settings close', async () => {
  const { store, post, unmount } = setup(
    {
      providers: [added('openai', { api_key: true })],
      choices: [
        choice('grok-bin', { install_url: 'https://docs.x.ai/build/overview#install' }),
        choice('openai', { id: 'openai-2', api_key: true }),
      ],
    },
    (request, status) => {
      if (request.op !== 'add') return;
      if (request.api_key === 'bad') throw new Error('disk full');
      status.providers.push(added(request.provider, { type: request.type, api_key: true }));
    },
  );
  expect(await screen.findByText('openai')).toBeVisible();
  expect(screen.queryByText('grok-bin')).toBeNull();

  await openAdd('openai');
  const name = screen.getByLabelText('Name');
  expect(name).toHaveValue('openai-2');
  expect(name).toHaveFocus();
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
  fireEvent.input(name, { target: { value: 'work' } });
  fireEvent.input(screen.getByLabelText('API key'), { target: { value: 'bad' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('disk full');
  expect(name).toHaveValue('work');

  fireEvent.input(screen.getByLabelText('API key'), { target: { value: ' key ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add' }));
  const row = (await screen.findByText('work')).closest('li') as HTMLElement;
  expect(within(row).getByText('openai')).toBeVisible();
  expect(post.mock.lastCall?.[1]).toEqual({
    op: 'add',
    type: 'openai',
    provider: 'work',
    api_key: 'key',
  });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Add provider' })).toHaveFocus());
  unmount();
  await waitFor(() => expect(store.providers.value.map(({ id }) => id)).toEqual(['openai']));
});

it('signs in with a code and returns to the list once approved', async () => {
  vi.useFakeTimers();
  try {
    const pending = added('copilot', {
      configured: false,
      sign_in: true,
      removable: false,
      sign_in_url: 'https://github.com/login/device',
      sign_in_code: 'ABCD-1234',
    });
    const { status } = setup(
      { providers: [], choices: [choice('copilot', { sign_in: true })] },
      ({ op }, current) => {
        if (op === 'add' || op === 'sign_in') current.providers = [pending];
        if (op === 'cancel_sign_in') current.providers = [];
      },
    );
    const settle = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    const start = async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
      await settle();
    };
    await settle();
    fireEvent.click(screen.getByRole('button', { name: 'Add provider' }));
    fireEvent.click(screen.getByRole('button', { name: 'copilot' }));
    await start();
    expect(screen.getByRole('button', { name: 'Copy code ABCD-1234' })).toHaveTextContent(
      'ABCD-1234',
    );
    const link = screen.getByRole('link', { name: 'Continue on GitHub' });
    expect(link).toHaveAttribute('href', 'https://github.com/login/device');
    expect(link).toHaveFocus();
    fireEvent.click(link);
    await settle();
    expect(copyText).toHaveBeenCalledWith('ABCD-1234');
    expect(screen.getByText('Copied')).toBeVisible();
    expect(link).toHaveTextContent('Waiting for GitHub…');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel copilot sign-in' }));
    await settle();
    expect(status.providers).toEqual([]);

    await start();
    status.providers = [
      added('copilot', {
        configured: false,
        sign_in: true,
        removable: false,
        error: 'Sign-in was declined',
      }),
    ];
    await settle(2000);
    expect(screen.getByRole('alert')).toHaveTextContent('Sign-in was declined');

    fireEvent.click(screen.getByRole('button', { name: 'Sign in to copilot' }));
    await settle();
    expect(screen.queryByRole('alert')).toBeNull();
    status.providers = [added('copilot', { sign_in: true })];
    await settle(2000);
    expect(screen.getByRole('button', { name: 'Add provider' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'More actions for copilot' })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it('ignores a late focus refresh after cancelling a sign-in', async () => {
  const pending = {
    providers: [added('copilot', { configured: false, sign_in_url: 'https://example.test' })],
    choices: [],
  };
  const { store } = setup(pending, ({ op }, current) => {
    if (op === 'cancel_sign_in') current.providers = [];
  });
  const cancel = await screen.findByRole('button', { name: 'Cancel copilot sign-in' });
  const stale = deferred<ProviderSettingsStatus>();
  vi.mocked(store.api.post).mockReturnValueOnce(stale.promise);
  fireEvent.focus(window);
  fireEvent.click(cancel);
  expect(await screen.findByText('No providers are available.')).toBeVisible();
  await act(async () => stale.resolve(pending));
  expect(screen.queryByRole('button', { name: 'Cancel copilot sign-in' })).toBeNull();
});

it('offers sign-in once the tool is installed and sends back the code', async () => {
  let attempts = 0;
  const { status, post } = setup(
    {
      providers: [],
      choices: [
        choice('agy-bin', { sign_in: true, install_url: 'https://antigravity.google/docs' }),
      ],
    },
    ({ op }, current) => {
      if (op === 'reply_sign_in' && attempts++ === 0) throw new Error('Could not send code');
      if (op === 'add')
        current.providers = [
          added('agy-bin', {
            configured: false,
            sign_in: true,
            sign_in_url: 'https://accounts.google.com/auth',
            sign_in_reply: true,
          }),
        ];
    },
  );
  await openAdd('agy-bin');
  expect(screen.getByRole('link', { name: 'Install agy-bin' })).toHaveFocus();
  expect(screen.getByRole('link', { name: 'Install agy-bin' })).toHaveAttribute(
    'href',
    'https://antigravity.google/docs',
  );
  status.choices = [choice('agy-bin', { sign_in: true })];
  fireEvent.focus(window);
  fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }));
  expect(await screen.findByRole('link', { name: 'Continue on Google' })).toHaveAttribute(
    'href',
    'https://accounts.google.com/auth',
  );
  expect(screen.getByRole('button', { name: 'Finish' })).toBeDisabled();
  fireEvent.input(screen.getByLabelText('Code from Google'), { target: { value: ' 4/code ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not send code');
  expect(screen.getByLabelText('Code from Google')).toHaveValue(' 4/code ');
  fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
  expect(post.mock.lastCall?.[1]).toEqual({
    op: 'reply_sign_in',
    provider: 'agy-bin',
    code: '4/code',
  });
  expect(await screen.findByRole('link', { name: 'Waiting for Google…' })).toBeVisible();
});

it('needs only a name to bring back a provider that is ready, unless it is renamed', async () => {
  const { post } = setup(
    { providers: [], choices: [choice('claude-bin', { ready: true, sign_in: true })] },
    (request, status) => {
      if (request.op === 'add')
        status.providers = [added(request.provider, { type: request.type })];
    },
  );
  await openAdd('anthropic');
  const name = screen.getByLabelText('Name');
  expect(name).toHaveValue('claude-bin');
  expect(screen.getByRole('button', { name: 'Add' })).toBeEnabled();
  fireEvent.input(name, { target: { value: 'My Work' } });
  expect(name).toHaveValue('my-work');
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  expect(await screen.findByRole('button', { name: 'More actions for my-work' })).toBeVisible();
  expect(post.mock.lastCall?.[1]).toMatchObject({ type: 'claude-bin', provider: 'my-work' });
});

it('signs out or removes after confirming', async () => {
  const { post } = setup(
    {
      providers: [
        added('chatgpt', { sign_in: true, sign_out: true }),
        added('claude-bin', { sign_in: true, sign_out: true, shared_login: 'claude' }),
        added('openai', { api_key: true }),
      ],
      choices: [],
    },
    (request, status) => {
      if (request.op === 'remove')
        status.providers = status.providers.filter(({ id }) => id !== request.provider);
    },
  );
  const closeSettings = vi.fn();
  document.addEventListener('keydown', closeSettings);
  fireEvent.click(await screen.findByRole('button', { name: 'More actions for chatgpt' }));
  fireEvent.keyDown(screen.getByRole('menuitem', { name: 'Sign out' }), { key: 'Escape' });
  document.removeEventListener('keydown', closeSettings);
  expect(screen.queryByRole('menu')).toBeNull();
  expect(closeSettings).not.toHaveBeenCalled();

  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  post.mockClear();
  await chooseAction('chatgpt', 'Sign out');
  expect(post).not.toHaveBeenCalled();
  confirm.mockReturnValue(true);
  await chooseAction('chatgpt', 'Sign out');
  await waitFor(() => expect(screen.queryByText('chatgpt')).toBeNull());
  await chooseAction('claude-bin', 'Sign out');
  expect(confirm).toHaveBeenLastCalledWith(
    'Sign out of claude-bin on this server? This also signs out the claude command.',
  );
  await waitFor(() => expect(screen.queryByText('claude-bin')).toBeNull());
  await chooseAction('openai', 'Remove');
  await waitFor(() => expect(screen.queryByText('openai')).toBeNull());
});

it('edits the name and key of a provider in one form', async () => {
  const { post } = setup(
    {
      providers: [added('chatgpt', { sign_in: true }), added('openai', { api_key: true })],
      choices: [],
    },
    (request, status) => {
      if (request.op !== 'edit') return;
      if (request.api_key === 'bad') throw new Error('disk full');
      status.providers.find(({ id }) => id === request.provider)!.display_name = request.name;
    },
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Edit chatgpt' }));
  expect(screen.getByLabelText('Name')).toHaveFocus();
  expect(screen.queryByLabelText('API key')).toBeNull();
  expect(screen.queryByLabelText('Config')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Back' }));
  expect(screen.getByRole('button', { name: 'Edit chatgpt' })).toHaveFocus();
  expect(post).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: 'Edit openai' }));
  const name = screen.getByLabelText('Name');
  const key = screen.getByLabelText('API key');
  expect(name).toHaveValue('openai');
  expect(key).toHaveValue('');
  fireEvent.input(name, { target: { value: ' Work account ' } });
  fireEvent.input(key, { target: { value: 'bad' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('disk full');
  expect(key).toHaveValue('bad');
  fireEvent.input(key, { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(await screen.findByRole('button', { name: 'Edit Work account' })).toHaveFocus();
  expect(screen.getByText('openai')).toBeVisible();
  expect(post.mock.lastCall?.[1]).toEqual({ op: 'edit', provider: 'openai', name: 'Work account' });
});

it('edits the config of a custom provider', async () => {
  const saved = '{\n  "type": "vllm",\n  "api_key": "saved-key",\n  "model": "big"\n}';
  const { post } = setup(
    { providers: [added('corp', { type: 'vllm', api_key: true, custom: true })], choices: [] },
    () => undefined,
    { config: saved },
  );
  expect(await screen.findByText('corp')).toBeVisible();
  expect(screen.queryByText('vllm')).toBeNull();
  fireEvent.click(await screen.findByRole('button', { name: 'Edit corp' }));
  expect(screen.queryByLabelText('API key')).toBeNull();
  const config = await screen.findByLabelText('Config');
  expect(config).toHaveValue(saved);
  const edited = saved.replace('big', 'bigger');
  fireEvent.input(config, { target: { value: edited } });
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  await screen.findByRole('button', { name: 'Edit corp' });
  expect(post.mock.lastCall?.[1]).toEqual({
    op: 'edit',
    provider: 'corp',
    name: 'corp',
    config: edited,
    revision: 'v1',
  });
});

it('adds a custom provider from its config and keeps the text when it is refused', async () => {
  const { post } = setup(
    { providers: [], choices: [choice('custom', { id: '', custom: true })] },
    (request, status) => {
      if (request.op !== 'add') return;
      if (!request.config?.includes('https://')) throw new Error('base_url or url is required');
      status.providers = [added(request.provider, { type: 'vllm' })];
    },
  );
  await openAdd('custom');
  expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled();
  fireEvent.input(screen.getByLabelText('Name'), { target: { value: 'mine' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('base_url or url is required');
  const config = screen.getByLabelText('Config');
  expect((config as HTMLTextAreaElement).value).toContain('"base_url": ""');
  const source = '{"type": "vllm", "base_url": "https://llm.example/v1"}';
  fireEvent.input(config, { target: { value: source } });
  fireEvent.click(screen.getByRole('button', { name: 'Add' }));
  expect(await screen.findByRole('button', { name: 'More actions for mine' })).toBeVisible();
  expect(post.mock.lastCall?.[1]).toEqual({
    op: 'add',
    type: 'custom',
    provider: 'mine',
    config: source,
  });
});

it('shows the key limit and groups the expanded windows by model, longest first', async () => {
  const now = Math.floor(Date.now() / 1000);
  const hour = 3600;
  setup(
    {
      providers: [added('chatgpt', { sign_in: true }), added('openai', { api_key: true })],
      choices: [],
    },
    () => undefined,
    {
      accounts: {
        chatgpt: {
          name: 'me@example.com',
          snapshot_at: now,
          limits: [
            {
              name: 'Codex · 5 hour window',
              group: 'Codex',
              used_percent: 84,
              duration_minutes: 300,
              resets_at: now + 15 * 60,
            },
            {
              name: 'Codex · 1 week window',
              group: 'Codex',
              used_percent: 28.7,
              duration_minutes: 10080,
              resets_at: now + 94 * hour,
              detail: 'Includes priority requests',
            },
          ],
        },
      },
    },
  );
  const usage = await screen.findByRole('button', {
    name: /chatgpt usage, Codex, 1 week, 29% used/,
  });
  expect(usage).toHaveAccessibleName(/44% of window elapsed, 35% left at reset/);
  expect(usage).toHaveTextContent('35% left at reset');
  expect(screen.getByText('Even pace')).toBeVisible();
  expect(screen.getByText('me@example.com')).toBeVisible();
  expect(screen.queryByRole('button', { name: /openai usage/ })).toBeNull();
  expect(screen.queryByRole('list', { name: 'chatgpt limits' })).toBeNull();
  fireEvent.click(usage);
  const list = screen.getByRole('list', { name: 'chatgpt limits' });
  expect(usage).toHaveAttribute('aria-expanded', 'true');
  expect(usage).toHaveAttribute('aria-controls', list.id);
  const limits = within(list);
  expect(limits.getByRole('heading', { name: 'Codex' })).toBeVisible();
  expect(limits.getAllByRole('img').map((meter) => meter.getAttribute('aria-label'))).toEqual([
    '29% used, 44% of window elapsed',
    '84% used, 95% of window elapsed',
  ]);
  expect(limits.getByText('35% left at reset')).toBeVisible();
  expect(limits.getByText('Resets in 15m')).toBeVisible();
  expect(limits.getByText('Resets in 3d 22h')).toBeVisible();
  expect(limits.getByText('Includes priority requests')).toBeVisible();
  fireEvent.click(usage);
  expect(screen.queryByRole('list', { name: 'chatgpt limits' })).toBeNull();
});

it('lists providers with limits first, keeping display-name order in each group', async () => {
  setup(
    {
      providers: [
        added('alpha'),
        added('work', { display_name: 'Bravo' }),
        added('charlie'),
        added('delta'),
      ],
      choices: [],
    },
    () => undefined,
    {
      accounts: {
        work: { limits: [{ name: 'Weekly', used_percent: 0 }] },
        delta: { limits: [{ name: 'Weekly', used_percent: 95 }] },
      },
    },
  );
  await screen.findByRole('button', { name: /delta usage/ });
  expect(screen.getAllByRole('button', { name: /^Edit / }).map((row) => row.textContent)).toEqual([
    'Bravo',
    'delta',
    'alpha',
    'charlie',
  ]);
});

it('expands and collapses all reported limits without affecting provider actions', async () => {
  const account = { limits: [{ name: 'Monthly usage', used_percent: 25 }] };
  setup({ providers: [added('one'), added('two'), added('three')], choices: [] }, () => undefined, {
    accounts: { one: account, two: account },
  });
  const one = await screen.findByRole('button', { name: /one usage/ });
  expect(one).toHaveTextContent('No forecast');
  fireEvent.click(one);
  fireEvent.click(screen.getByRole('button', { name: 'Expand all' }));
  expect(screen.getAllByRole('list', { name: / limits$/ })).toHaveLength(2);
  expect(screen.getAllByText('Monthly usage')).toHaveLength(2);
  expect(screen.getAllByText('No reset time')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Collapse all' }));
  expect(screen.queryByRole('list', { name: / limits$/ })).toBeNull();
  expect(screen.getByRole('button', { name: 'Edit one' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'More actions for one' })).toBeVisible();
});

it('shows a shared limit warning without claiming either window has run out', async () => {
  const account = {
    limits: [
      {
        name: 'Codex',
        group: 'Codex',
        group_reached: true,
        duration_minutes: 300,
        used_percent: 10,
      },
      {
        name: 'Codex',
        group: 'Codex',
        group_reached: true,
        duration_minutes: 10080,
        used_percent: 60,
      },
    ],
  };
  setup({ providers: [added('chatgpt')], choices: [] }, () => undefined, {
    accounts: { chatgpt: account },
  });
  const usage = await screen.findByRole('button', { name: 'chatgpt usage, Codex · Limit reached' });
  expect(usage).not.toHaveTextContent('%');
  fireEvent.click(usage);
  const limits = within(screen.getByRole('list', { name: 'chatgpt limits' }));
  expect(limits.getByRole('heading', { name: 'Codex · Limit reached' })).toBeVisible();
  expect(limits.getAllByText(/Limit reached/)).toHaveLength(1);
  expect(limits.getByText('10%')).toBeVisible();
  expect(limits.getByText('60%')).toBeVisible();
});

it('updates countdowns and retires expired readings without moving the pace marker', async () => {
  vi.useFakeTimers();
  try {
    const now = Date.now() / 1000;
    const account = {
      snapshot_at: now,
      limits: [{ name: 'Session', used_percent: 100, duration_minutes: 300, resets_at: now + 120 }],
    };
    setup({ providers: [added('one')], choices: [] }, () => undefined, {
      accounts: { one: account },
    });
    const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    await advance(0); // read the list
    await advance(0); // read the account
    const usage = screen.getByRole('button', { name: /one usage/ });
    expect(usage).toHaveAccessibleName(/99% of window elapsed, Limit reached, Resets in 2m/);
    await advance(60_000);
    expect(usage).toHaveAccessibleName(/99% of window elapsed, Limit reached, Resets in 1m/);
    await advance(60_000);
    expect(usage).toHaveTextContent('Reset passed');
    expect(usage).not.toHaveTextContent('100%');
  } finally {
    vi.useRealTimers();
  }
});

it('offers one entry per vendor, then a subscription or an API key', async () => {
  const { post } = setup(
    {
      providers: [],
      choices: [
        choice('anthropic', { api_key: true }),
        choice('chatgpt', { sign_in: true }),
        choice('claude-bin', { sign_in: true }),
        choice('openai', { api_key: true }),
        choice('custom', { id: '', custom: true }),
      ],
    },
    () => undefined,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Add provider' }));
  const listed = screen.getAllByRole('listitem').map((item) => item.textContent);
  expect(listed).toEqual(['custom', 'anthropic', 'openai']);
  fireEvent.click(screen.getByRole('button', { name: 'openai' }));
  expect(screen.getByRole('radio', { name: 'Subscription' })).toBeChecked();
  expect(screen.getByLabelText('Name')).toHaveValue('chatgpt');
  expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
  fireEvent.click(screen.getByRole('radio', { name: 'API key' }));
  expect(screen.getByLabelText('Name')).toHaveValue('openai');
  fireEvent.input(screen.getByLabelText('API key', { selector: '[type=password]' }), {
    target: { value: 'key' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Add' }));
  expect(post.mock.lastCall?.[1]).toEqual({
    op: 'add',
    type: 'openai',
    provider: 'openai',
    api_key: 'key',
  });
});
