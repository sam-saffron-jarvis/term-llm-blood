import { useEffect, useId, useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import { describeContext, readContext } from '../domain/context-meter';
import { compactModelLabel } from '../domain/runtime';
import { ContextRing } from './ContextRing';
import { lazyPopover } from './lazyPopover';

const LazyContextCard = lazyPopover('context details', () =>
  import('./ContextCard').then(({ ContextCard }) => ContextCard),
);

/**
 * Ring for the active session's approximate context occupancy. It opens a
 * details card with compaction controls, loaded on demand.
 */
export function ContextMeter() {
  const store = useStore();
  const [open, setOpen] = useState(false);
  const cardID = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const session = store.draftActive.value ? null : store.activeSession.value;
  const usage = session?.contextUsage;
  const visible = Boolean(usage && usage.usedTokens > 0);
  // A card left open must not reappear for another session or a later reading.
  useEffect(() => setOpen(false), [session?.id, visible]);
  if (!session || !usage || !visible) return null;

  const reading = readContext(usage);
  const summary = `Context window: ${describeContext(reading)}`;
  const model = compactModelLabel(session.activeModel || '');
  const close = () => {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  };
  return (
    <>
      <button
        ref={trigger}
        type="button"
        class="composer-icon-btn context-meter"
        data-tone={reading.tone}
        aria-haspopup="dialog"
        aria-controls={cardID}
        aria-expanded={open}
        aria-label={summary}
        title={summary}
        onPointerEnter={() => void LazyContextCard.preload()}
        onFocus={() => void LazyContextCard.preload()}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <ContextRing reading={reading} size={16} stroke={2.25} />
      </button>
      {open && (
        <LazyContextCard
          id={cardID}
          reading={reading}
          hint={reading.estimated ? (model ? `${model} · estimated` : 'Estimated') : model}
          trigger={trigger}
          onClose={close}
        />
      )}
    </>
  );
}
