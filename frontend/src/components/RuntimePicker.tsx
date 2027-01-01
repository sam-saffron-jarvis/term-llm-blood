import { useEffect, useId, useRef } from 'preact/hooks';
import { useStore } from '../app/context';
import { speedTierName } from '../domain/runtime';
import { lazyPopover } from './lazyPopover';
import { SpeedBolts } from './SpeedBolts';

export const RuntimeSettings = lazyPopover('runtime settings', () =>
  import('./RuntimeSettings').then((module) => module.RuntimeSettings),
);

export function RuntimePicker() {
  const store = useStore();
  const open = store.runtime.pickerOpen;
  useEffect(
    () => () => {
      open.value = false;
    },
    [open],
  );
  const popoverID = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  // The selected runtime is the target of an in-progress model swap. Keep it
  // visible while the durable session still reports the previous runtime; if
  // cancelled, the selected target remains ready for the next reply.
  const runtime = store.effectiveRuntime();
  const { providerID, selectedModel, fallbackModel, modelName, effort, speedTier } = runtime;
  const runtimePending = runtime.pending;
  const close = () => {
    open.value = false;
    trigger.current?.focus({ preventScroll: true });
  };
  const displayModel = runtimePending ? 'Loading runtime…' : modelName || 'Auto';
  const providers = store.providers.value;
  const providerName =
    !runtimePending && providers.length > 1
      ? providers.find(({ id }) => id === providerID)?.name || providerID
      : '';
  const speedBadge =
    runtimePending ||
    !speedTier ||
    ['auto', 'default', 'standard'].includes(speedTier.toLowerCase())
      ? ''
      : speedTierName(speedTier).toLowerCase();
  const label = [displayModel, providerName, speedBadge, effort && `${effort} effort`]
    .filter(Boolean)
    .join(', ');
  return (
    <>
      <button
        ref={trigger}
        type="button"
        class="composer-runtime"
        aria-haspopup="dialog"
        aria-controls={popoverID}
        aria-expanded={open.value}
        aria-label={`Runtime settings: ${label}`}
        aria-busy={runtimePending || undefined}
        title={label}
        onPointerEnter={() => void RuntimeSettings.preload()}
        onFocus={() => void RuntimeSettings.preload()}
        onClick={() => {
          if (open.value) close();
          else open.value = true;
        }}
      >
        <span class={`chip-label ${!selectedModel && fallbackModel ? 'stats-muted' : ''}`}>
          {displayModel}
        </span>
        {!runtimePending && effort && <span class="composer-runtime-effort">{effort}</span>}
        {speedBadge && <SpeedBolts tier={speedTier} />}
      </button>
      {open.value && (
        <RuntimeSettings id={popoverID} trigger={trigger} runtime={runtime} onClose={close} />
      )}
    </>
  );
}
