import type { ComponentChildren } from 'preact';
import { useStore } from '../app/context';
import {
  ULTRAFAST_TIER,
  compactModelLabel,
  type EffectiveRuntime,
  type ModelOption,
  type SpeedTier,
} from '../domain/runtime';
import { Icon } from './Icon';
import { RuntimeMCP } from './RuntimeMCP';
import { SpeedBolts } from './SpeedBolts';
import { runtimeRowKey } from './runtime-row-key';

export const submenuTitles = {
  models: 'More models',
  providers: 'Providers',
  mcp: 'MCP servers',
  speed: 'Speed',
  reasoning: 'Reasoning mode',
};

export type RuntimeSubmenuName = keyof typeof submenuTitles;

export const reasoningModes = [
  { id: 'standard', label: 'Standard' },
  { id: 'pro', label: 'Pro' },
];

const standardSpeed = { id: '', name: 'Standard', description: 'Normal speed and usage.' };

const speedDetail = ({ id, description }: SpeedTier) =>
  !id || /usage/i.test(description)
    ? description
    : [
        description.trim().replace(/\.$/, ''),
        id === ULTRAFAST_TIER ? 'Several times the normal usage.' : 'Increased usage.',
      ]
        .filter(Boolean)
        .join('. ');

export const modelChoices = (models: ModelOption[]) =>
  models.map(({ id, name }) => ({ id, label: compactModelLabel(name) }));

export function RuntimeChoices({
  label,
  options,
  selected,
  disabled,
  numbered = true,
  onSelect,
}: {
  label: string;
  options: { id: string; label: ComponentChildren }[];
  selected: string;
  disabled?: boolean;
  numbered?: boolean;
  onSelect: (id: string) => void;
}) {
  return (
    <div role="radiogroup" aria-label={label}>
      {options.map((option, index) => {
        const numberKey = numbered ? runtimeRowKey(index, disabled) : undefined;
        return (
          <button
            key={option.id}
            type="button"
            role="radio"
            class="runtime-row"
            data-number-key={numberKey}
            aria-checked={option.id === selected}
            disabled={disabled}
            onClick={() => onSelect(option.id)}
          >
            <span class="runtime-row-label">{option.label}</span>
            {option.id === selected ? (
              <Icon name="check" class="runtime-row-check" />
            ) : (
              numberKey && (
                <span class="runtime-row-value runtime-row-key" aria-hidden="true">
                  {numberKey}
                </span>
              )
            )}
          </button>
        );
      })}
    </div>
  );
}

function ManageRow({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <div class="runtime-section runtime-manage">
      <button type="button" class="runtime-row" onClick={onClick}>
        {label}
      </button>
    </div>
  );
}

export function RuntimeSubmenu({
  name,
  runtime: { providerID, selection, tiers, speedTier, locked },
  models,
  onSpeed,
  onBack,
  onClose,
}: {
  name: RuntimeSubmenuName;
  runtime: EffectiveRuntime;
  models: ModelOption[];
  onSpeed: (tier: string) => void;
  onBack: () => void;
  onClose: () => void;
}) {
  const store = useStore();
  const label = submenuTitles[name];
  switch (name) {
    case 'models':
      return (
        <RuntimeChoices
          label={label}
          options={modelChoices(models)}
          selected={selection.model}
          disabled={locked}
          onSelect={(id) => {
            store.setPreference('model', id);
            onBack();
          }}
        />
      );
    case 'providers':
      return (
        <>
          <RuntimeChoices
            label={label}
            options={store.providers.value.map(({ id, name }) => ({ id, label: name }))}
            selected={providerID}
            disabled={locked}
            onSelect={(id) => {
              if (id !== providerID) store.setPreference('provider', id);
              onBack();
            }}
          />
          {!store.linkedDevicesMode.value && (
            <ManageRow
              label="Manage providers"
              onClick={() => {
                onClose();
                store.settingsTab.value = 'providers';
                store.modal.value = 'settings';
              }}
            />
          )}
        </>
      );
    case 'mcp':
      return (
        <>
          <RuntimeMCP />
          <ManageRow
            label="Manage MCPs"
            onClick={() => {
              onClose();
              store.modal.value = 'mcp';
              void store.loadMCP();
            }}
          />
        </>
      );
    case 'speed':
      return (
        <RuntimeChoices
          label={label}
          options={[standardSpeed, ...tiers].map((tier) => ({
            id: tier.id,
            label: (
              <>
                <span class="speed-name">
                  {tier.name} <SpeedBolts tier={tier.id} />
                </span>{' '}
                <small>{speedDetail(tier)}</small>
              </>
            ),
          }))}
          selected={speedTier}
          onSelect={(id) => {
            onSpeed(id);
            onBack();
          }}
        />
      );
    case 'reasoning':
      return (
        <RuntimeChoices
          label={label}
          options={reasoningModes}
          selected={store.selectedReasoningMode.value}
          disabled={locked}
          onSelect={(id) => {
            store.setPreference('reasoning', id);
            onBack();
          }}
        />
      );
  }
}
