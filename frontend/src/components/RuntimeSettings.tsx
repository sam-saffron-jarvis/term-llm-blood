import '../styles/features/chip-popover.css';
import '../styles/features/runtime-menu.css';
import type { RefObject } from 'preact';
import { useLayoutEffect, useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import type { EffectiveRuntime } from '../domain/runtime';
import { observePopoverPosition, positionPopover } from '../platform/browser';
import { containPopoverScroll } from '../platform/popover-scroll';
import type { AppStore } from '../stores/app-store';
import { extensionRuntime, reportExtensionError } from '../stores/extension-runtime';
import type { RuntimePickerMount } from '../stores/extension-runtime-api';
import { RuntimeMenu, type OpenSubmenu } from './RuntimeMenu';

export interface RuntimeSettingsProps {
  id: string;
  trigger: RefObject<HTMLButtonElement | null>;
  runtime: EffectiveRuntime;
  onClose: () => void;
}

function activeRuntimePicker(store: AppStore): RuntimePickerMount | null {
  if (extensionRuntime.safeMode.peek()) return null;
  const mounts = store.extensionProjects.peek()?.runtime.pickerMounts.peek();
  if (!mounts?.length) return null;
  const loaded = extensionRuntime.loaded.peek();
  for (let i = mounts.length - 1; i >= 0; i -= 1) {
    if (loaded.includes(mounts[i].extension)) return mounts[i];
  }
  return null;
}

function focusPanel(dialog: HTMLDialogElement) {
  dialog.querySelector<HTMLElement>('.runtime-panel')?.focus({ preventScroll: true });
}

function isOutsideDialog(
  dialog: HTMLDialogElement,
  event: { target: EventTarget | null; clientX: number; clientY: number },
): boolean {
  if (event.target !== dialog) return false;
  const rect = dialog.getBoundingClientRect();
  if (rect.width === 0 && rect.height === 0) return true;
  return (
    event.clientX < rect.left ||
    event.clientX > rect.right ||
    event.clientY < rect.top ||
    event.clientY > rect.bottom
  );
}

function RuntimePickerSlotView({
  mount,
  onFallback,
}: {
  mount: RuntimePickerMount;
  onFallback: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const fallbackRef = useRef(onFallback);
  fallbackRef.current = onFallback;

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    let active = true;
    let fellBack = false;
    let cleanup: (() => void) | undefined;

    const runCleanup = () => {
      const fn = cleanup;
      cleanup = undefined;
      if (typeof fn !== 'function') return;
      try {
        fn();
      } catch (error) {
        reportExtensionError(mount.extension, error);
      }
    };

    const showDefault = () => {
      if (!active || fellBack) return;
      fellBack = true;
      fallbackRef.current();
    };

    try {
      const result = mount.render({ element, showDefault });
      if (typeof result === 'function') cleanup = result;
      const hasContent = element.childElementCount > 0 || Boolean(element.textContent?.trim());
      if (fellBack || !hasContent) {
        runCleanup();
        element.replaceChildren();
        if (!fellBack) {
          fellBack = true;
          fallbackRef.current();
        }
      }
    } catch (error) {
      element.replaceChildren();
      reportExtensionError(mount.extension, error);
      if (!fellBack) {
        fellBack = true;
        fallbackRef.current();
      }
    }

    return () => {
      active = false;
      runCleanup();
      element.replaceChildren();
    };
  }, [mount]);

  return <div ref={ref} class="runtime-picker-extension" data-extension-slot={mount.extension} />;
}

/**
 * Model, effort and speed for the next reply. Loaded when the message box's
 * runtime button is first used.
 */
export function RuntimeSettings({ id, trigger, runtime, onClose }: RuntimeSettingsProps) {
  const store = useStore();
  const [submenu, setSubmenu] = useState<OpenSubmenu>('');
  const [openingMount] = useState<RuntimePickerMount | null>(() => activeRuntimePicker(store));
  const [showNative, setShowNative] = useState(false);
  const popover = useRef<HTMLDialogElement>(null);
  const backdropPointer = useRef<number | null>(null);
  const backdropDismissReady = useRef(false);

  const mounts = store.extensionProjects.value?.runtime.pickerMounts.value;
  const useCustomPicker =
    !showNative &&
    openingMount !== null &&
    !extensionRuntime.safeMode.value &&
    extensionRuntime.loaded.value.includes(openingMount.extension) &&
    Boolean(mounts?.some((entry) => entry.key === openingMount.key));
  const prevCustomPicker = useRef(useCustomPicker);

  useLayoutEffect(() => {
    if (!trigger.current || !popover.current) return;
    positionPopover(trigger.current, popover.current, true);
    focusPanel(popover.current);
    const stopPositioning = observePopoverPosition(trigger.current, popover.current, true);
    const stopScrollContainment = containPopoverScroll(popover.current);
    return () => {
      stopPositioning();
      stopScrollContainment();
    };
  }, [trigger]);
  useLayoutEffect(() => {
    const switchedToNative = prevCustomPicker.current && !useCustomPicker;
    prevCustomPicker.current = useCustomPicker;
    if (!switchedToNative || !popover.current) return;
    if (trigger.current) positionPopover(trigger.current, popover.current, true);
    if (!popover.current.contains(document.activeElement)) {
      focusPanel(popover.current);
    }
  }, [trigger, useCustomPicker]);
  const close = () => {
    const panel = popover.current;
    if (panel && typeof panel.close === 'function') panel.close();
    onClose();
  };
  return (
    <dialog
      ref={popover}
      id={id}
      class="chip-popover chip-popover-runtime"
      aria-label="Runtime settings"
      onCancel={(event) => {
        event.preventDefault();
        if (submenu) setSubmenu('');
        else close();
      }}
      onPointerDown={(event) => {
        backdropDismissReady.current = false;
        backdropPointer.current =
          event.button === 0 && isOutsideDialog(event.currentTarget, event)
            ? event.pointerId
            : null;
      }}
      onPointerUp={(event) => {
        const startedOutside = backdropPointer.current === event.pointerId;
        backdropPointer.current = null;
        backdropDismissReady.current =
          startedOutside && isOutsideDialog(event.currentTarget, event);
      }}
      onPointerCancel={() => {
        backdropPointer.current = null;
        backdropDismissReady.current = false;
      }}
      onClick={(event) => {
        const ready = backdropDismissReady.current;
        backdropDismissReady.current = false;
        if (ready && isOutsideDialog(event.currentTarget, event)) close();
      }}
    >
      {useCustomPicker ? (
        <div class="runtime-panel" tabIndex={-1}>
          <RuntimePickerSlotView mount={openingMount} onFallback={() => setShowNative(true)} />
        </div>
      ) : (
        <RuntimeMenu runtime={runtime} submenu={submenu} onSubmenu={setSubmenu} onClose={close} />
      )}
    </dialog>
  );
}
