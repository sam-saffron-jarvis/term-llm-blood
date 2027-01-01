import { act, render } from '@testing-library/preact';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { DiffLine } from '../domain/types';
import { useDiffHighlighting } from './useDiffHighlighting';

const chunk = vi.hoisted(() => {
  const ready = new Set(['js']);
  let deliver = () => {};
  let deliverGrammars = () => {};
  const arrived = new Promise<void>((resolve) => (deliver = resolve));
  const grammars = new Promise<void>((resolve) => (deliverGrammars = resolve));
  const highlighter = {
    languageReady: (language: string) => ready.has(language),
    loadLanguage: (language: string) => grammars.then(() => void ready.add(language)),
    highlightDiffLine: (source: string, language: string) =>
      ready.has(language) ? `${language}:${source}` : '',
  };
  return { deliver, deliverGrammars, module: arrived.then(() => highlighter) };
});
vi.mock('../domain/rich-highlight', () => chunk.module);
beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }));
afterEach(() => vi.useRealTimers());

const lines: DiffLine[] = [{ kind: 'add', content: 'const answer = 42;', newLine: 1 }];
function Preview({ language, enabled = true }: { language: string; enabled?: boolean }) {
  const { html, pending } = useDiffHighlighting(lines, language, 1, enabled);
  return <div>{pending ? 'Preparing code…' : html[0] || 'const answer = 42;'}</div>;
}
const flush = () => act(async () => void (await new Promise((resolve) => setImmediate(resolve))));
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

it('exposes usable plain diff rows if the optional highlighter never loads', async () => {
  const view = render(<Preview language="js" />);
  await flush();
  expect(view.container).toHaveTextContent('Preparing code…');
  await wait(250);
  expect(view.container).toHaveTextContent('const answer = 42;');
});

it('falls back when only the grammar is slow, and highlights when the file is reopened', async () => {
  chunk.deliver();
  const view = render(<Preview language="lua" />);
  await flush();
  expect(view.container).toHaveTextContent('Preparing code…');
  // Languages that are already here don't wait for another file's grammar.
  const js = render(<Preview language="js" />);
  await flush();
  expect(js.container).toHaveTextContent('js:const answer = 42;');

  await wait(250);
  expect(view.container.textContent).toBe('const answer = 42;');
  chunk.deliverGrammars();
  await wait(1_000);
  view.rerender(<Preview language="lua" />);
  await flush();
  expect(view.container.textContent).toBe('const answer = 42;');

  view.rerender(<Preview language="lua" enabled={false} />);
  await flush();
  view.rerender(<Preview language="lua" />);
  await flush();
  expect(view.container.textContent).toBe('lua:const answer = 42;');
});

it('waits for the new grammar when a mounted file changes language', async () => {
  const view = render(<Preview language="js" />);
  expect(view.container.textContent).toBe('js:const answer = 42;');
  view.rerender(<Preview language="swift" />);
  expect(view.container.textContent).toBe('Preparing code…');
  await flush();
  expect(view.container.textContent).toBe('swift:const answer = 42;');
});
