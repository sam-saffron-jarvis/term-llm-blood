import { expect, it, vi } from 'vitest';
import { decorateRichContent, renderMarkdown } from './markdown';
import { languageReady } from './rich-highlight';

const network = vi.hoisted(() => {
  let deliverLua = () => {};
  const lua = new Promise<void>((resolve) => (deliverLua = resolve));
  return { lua, deliverLua, luaRequests: 0, swiftOffline: true };
});
vi.mock('highlight.js/lib/languages/lua', async (importOriginal) => {
  network.luaRequests += 1;
  await network.lua;
  return importOriginal();
});
vi.mock('highlight.js/lib/languages/swift', async (importOriginal) => {
  if (network.swiftOffline) throw new Error('offline');
  return importOriginal();
});

function fences(...blocks: [language: string, source: string][]): HTMLElement {
  const root = document.createElement('div');
  root.innerHTML = renderMarkdown(
    blocks.map(([language, source]) => `\`\`\`${language}\n${source}\n\`\`\``).join('\n\n'),
  );
  return root;
}

const keywords = (root: HTMLElement) =>
  [...root.querySelectorAll('code')].map(
    (block) => block.querySelector('.hljs-keyword')?.textContent,
  );

it('highlights every block together once their grammars arrive, fetching each once', async () => {
  const root = fences(['go', 'func main() {}'], ['lua', 'local x = 1'], ['lua', 'return x']);
  expect(languageReady('lua')).toBe(false);
  const decorated = decorateRichContent(root, '');
  await vi.waitFor(() => expect(network.luaRequests).toBe(1));
  expect(keywords(root)).toEqual([undefined, undefined, undefined]);

  network.deliverLua();
  await decorated;
  expect(keywords(root)).toEqual(['func', 'local', 'return']);
  expect(languageReady('lua')).toBe(true);
  expect(network.luaRequests).toBe(1);
});

it('keeps other code highlighted when a grammar fails, and fetches it again next time', async () => {
  const source: [string, string][] = [
    ['go', 'func main() {}'],
    ['swift', 'let x = 1'],
  ];
  const offline = fences(...source);
  await decorateRichContent(offline, '');
  expect(keywords(offline)).toEqual(['func', undefined]);
  expect(offline.querySelectorAll('code')[1]).toHaveTextContent('let x = 1');

  network.swiftOffline = false;
  const online = fences(...source);
  await decorateRichContent(online, '');
  expect(keywords(online)).toEqual(['func', 'let']);
});
