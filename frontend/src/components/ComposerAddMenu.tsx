import type { RefObject, TargetedEvent } from 'preact';
import { useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import { Icon, type IconName } from './Icon';
import { useMenuKeyboard } from './Menu';

export function ComposerAddMenu({
  camera,
  canMCP,
  canGoal,
  canUseWorktrees,
}: {
  camera: RefObject<HTMLInputElement | null>;
  canMCP: boolean;
  canGoal: boolean;
  canUseWorktrees: boolean;
}) {
  const store = useStore();
  const [open, setOpen] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useMenuKeyboard(open, () => setOpen(false), trigger);
  const canAttach = store.composer.attachmentsAllowed.value;
  const canShareLocation = store.config.locationSharing;
  if (!canAttach && !canShareLocation && !canMCP && !canGoal && !canUseWorktrees) return null;
  const item = (icon: IconName, label: string, run: () => void) => (
    <button
      type="button"
      role="menuitem"
      onClick={() => {
        run();
        setOpen(false);
      }}
    >
      <span class="composer-add-menu-icon">
        <Icon name={icon} />
      </span>
      <span>{label}</span>
    </button>
  );
  const addFiles = (event: TargetedEvent<HTMLInputElement>) => {
    if (event.currentTarget.files) store.addAttachments(event.currentTarget.files);
    event.currentTarget.value = '';
  };
  return (
    <>
      <button
        ref={trigger}
        class="composer-icon-btn attach-btn"
        id="attachBtn"
        type="button"
        aria-label="Add"
        aria-haspopup="menu"
        aria-controls="addMenu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Icon name="add" />
      </button>
      {open && (
        <div ref={menu} class="composer-add-menu" id="addMenu" role="menu">
          {canAttach && item('add', 'Upload file', () => file.current?.click())}
          {canAttach && item('camera', 'Take photo', () => camera.current?.click())}
          {canShareLocation &&
            item('map-pin', 'Share current location', () => store.shareLocation())}
          {canMCP &&
            item('widgets', 'MCP servers', () => {
              store.modal.value = 'mcp';
              void store.loadMCP();
            })}
          {canGoal &&
            item('target', 'Set goal…', () => {
              store.modal.value = 'goal';
            })}
          {canUseWorktrees &&
            item('branch', 'Worktrees', () => {
              store.modal.value = 'worktrees';
              void store.loadWorktrees();
            })}
        </div>
      )}
      {canAttach && (
        <>
          <input
            ref={file}
            type="file"
            id="fileInput"
            multiple
            accept={store.attachmentAccept.value}
            hidden
            onChange={addFiles}
          />
          <input
            ref={camera}
            type="file"
            accept="image/*"
            capture="environment"
            aria-label="Take a photo"
            hidden
            onChange={addFiles}
          />
        </>
      )}
    </>
  );
}
