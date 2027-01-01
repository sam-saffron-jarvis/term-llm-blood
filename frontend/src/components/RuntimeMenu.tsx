import type { ComponentChildren } from 'preact';
import { useLayoutEffect, useRef } from 'preact/hooks';
import { useStore } from '../app/context';
import { supportsReasoningMode, type EffectiveRuntime, type ModelOption } from '../domain/runtime';
import { EffortSlider } from './EffortSlider';
import { Icon } from './Icon';
import {
  RuntimeChoices,
  RuntimeSubmenu,
  modelChoices,
  reasoningModes,
  submenuTitles,
  type RuntimeSubmenuName,
} from './RuntimeSubmenu';
import { SpeedBolts } from './SpeedBolts';
import { useSpeedNotice } from './useSpeedNotice';

export type OpenSubmenu = RuntimeSubmenuName | '';

const SHORTLIST = 4;

function splitModels(models: ModelOption[], selected: string) {
  const shortlist = models.slice(0, SHORTLIST);
  if (selected && !shortlist.some(({ id }) => id === selected))
    shortlist.push(models.find(({ id }) => id === selected) || { id: selected, name: selected });
  return {
    shortlist,
    more: models.filter(({ id }) => !shortlist.some((entry) => entry.id === id)),
  };
}

export function RuntimeMenu({
  runtime,
  submenu,
  onSubmenu,
  onClose,
}: {
  runtime: EffectiveRuntime;
  submenu: OpenSubmenu;
  onSubmenu: (submenu: OpenSubmenu) => void;
  onClose: () => void;
}) {
  const store = useStore();
  const menus = useRef<HTMLDivElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const opened = useRef<OpenSubmenu>('');
  const { notice, clearNotice } = useSpeedNotice(runtime);
  const { providerID, efforts, effort, tiers, speedTier, locked } = runtime;
  const model = runtime.selection.model;
  const providers = store.providers.value;
  const models = store.runtime.modelsFor(providerID);
  const { shortlist, more } = splitModels(models.length ? models : store.models.value, model);
  const linked = store.linkedDevicesMode.value;
  const mcpAllowed = !linked || store.linkedComposerActions.value.mcp;
  const pageTools = store.webMCP.available.value && store.webMCPEnabled.value;
  const mcpCount = store.mcpStore.selection().length + Number(pageTools);

  useLayoutEffect(() => {
    const previous = opened.current;
    opened.current = submenu;
    const row = menu.current?.querySelector<HTMLElement>(`[data-submenu="${previous}"]`);
    const target = submenu ? panel.current : previous && (row || menu.current);
    if (target) target.focus({ preventScroll: true });
  }, [submenu]);

  useLayoutEffect(() => {
    const row = menu.current?.querySelector<HTMLElement>(`[data-submenu="${submenu}"]`);
    if (!row || !menu.current || !panel.current) return;
    const main = menu.current.getBoundingClientRect();
    const { style, dataset } = panel.current;
    // Caps the panel's height, so set it before measuring.
    style.setProperty('--submenu-room', `${main.bottom - 8}px`);
    const { offsetWidth, offsetHeight } = panel.current;
    dataset.side = main.left < offsetWidth + 12 ? 'right' : 'left';
    const rowTop = row.getBoundingClientRect().top - main.top - menu.current.clientTop;
    style.top = `min(${rowTop}px - var(--panel-padding), ${main.height - offsetHeight}px)`;
  });

  const chooseModel = (id: string) => {
    store.setPreference('model', id);
    onSubmenu('');
  };
  const chooseEffort = (value: string) => {
    store.setPreference('effort', value);
    const sessionId = store.activeSessionId.peek();
    // Otherwise Auto would fall back to the effort this chat last used.
    if (!value && sessionId)
      store.runtime.explicitAutoEffort.value = { sessionId, provider: providerID, model };
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target as HTMLElement;
    const root = submenu && panel.current?.contains(target) ? panel.current : menu.current;
    const items = [
      ...(root?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)') || []),
    ].filter((item) => !item.matches('.runtime-back') || item.offsetParent);
    const at = items.indexOf(target);
    const numbered = menus.current?.querySelector<HTMLElement>(
      `[data-number-key="${Number(event.key)}"]`,
    );
    if (event.key === 'ArrowDown') items[(at + 1) % items.length]?.focus();
    else if (event.key === 'ArrowUp') items.at(at < 0 ? -1 : at - 1)?.focus();
    else if (event.key === 'ArrowRight' && target.dataset.submenu)
      onSubmenu(target.dataset.submenu as RuntimeSubmenuName);
    else if (event.key === 'ArrowLeft' && root === panel.current) onSubmenu('');
    else if (numbered) numbered.click();
    else return;
    event.preventDefault();
  };
  const submenuRow = (name: RuntimeSubmenuName, value?: ComponentChildren, spoken?: string) => (
    <button
      type="button"
      class="runtime-row"
      data-submenu={name}
      aria-label={spoken && `${submenuTitles[name]}: ${spoken}`}
      aria-haspopup="true"
      aria-expanded={submenu === name}
      onClick={() => onSubmenu(submenu === name ? '' : name)}
    >
      <span class="runtime-row-label">{submenuTitles[name]}</span>
      {value && <span class="runtime-row-value">{value}</span>}
      <Icon name="chevron-right" class="runtime-row-chevron" />
    </button>
  );
  const speed = tiers.find(({ id }) => id === speedTier)?.name || 'Standard';
  const reasoning =
    reasoningModes.find(({ id }) => id === store.selectedReasoningMode.value)?.label || 'Standard';
  return (
    <div ref={menus} class="runtime-menus" onKeyDown={onKeyDown}>
      <div ref={menu} class="runtime-panel runtime-menu" tabIndex={-1}>
        {providers.length > 1 && shortlist.length > 0 && (
          <div class="runtime-group">
            {providers.find(({ id }) => id === providerID)?.name || providerID}
          </div>
        )}
        {shortlist.length > 0 && (
          <RuntimeChoices
            label="Model"
            options={modelChoices(shortlist)}
            selected={model}
            disabled={locked}
            numbered={!submenu}
            onSelect={chooseModel}
          />
        )}
        {more.length > 0 && submenuRow('models')}
        <div class="runtime-section">
          <EffortSlider efforts={efforts} effort={effort} onChange={chooseEffort} />
          {tiers.length > 0 && submenuRow('speed', <SpeedBolts tier={speedTier} />, speed)}
          {notice && (
            <div class="speed-notice" role="status">
              {notice}
            </div>
          )}
          {supportsReasoningMode(runtime.model, 'pro') &&
            submenuRow('reasoning', reasoning, reasoning)}
        </div>
        <div class="runtime-section">
          {(!linked || providers.length > 1) && submenuRow('providers')}
          {mcpAllowed && submenuRow('mcp', mcpCount || '')}
        </div>
      </div>
      {submenu && (
        <div
          ref={panel}
          class="runtime-panel runtime-submenu"
          role="group"
          aria-label={submenuTitles[submenu]}
          tabIndex={-1}
          key={submenu}
        >
          <button type="button" class="runtime-row runtime-back" onClick={() => onSubmenu('')}>
            <Icon name="chevron-left" />
            {submenuTitles[submenu]}
          </button>
          <RuntimeSubmenu
            name={submenu}
            runtime={runtime}
            models={more}
            onSpeed={(tier) => {
              clearNotice();
              store.runtime.setSpeedTier(tier);
            }}
            onBack={() => onSubmenu('')}
            onClose={onClose}
          />
        </div>
      )}
    </div>
  );
}
