import { useRef, useState } from 'preact/hooks';
import { Icon, type IconName } from './Icon';
import { useMenuKeyboard } from './Menu';
import { useMenuFlip } from './useMenuFlip';

export interface ProviderAction {
  label: string;
  icon: IconName;
  run: () => void;
}

export function ProviderMenu({
  name,
  actions,
  disabled,
}: {
  name: string;
  actions: ProviderAction[];
  disabled: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const keyboard = useMenuKeyboard(open, () => setOpen(false), trigger);
  const { menu, up } = useMenuFlip(open);
  return (
    <div
      class="provider-setting-menu"
      onKeyDown={(event) => {
        if (event.key === 'Escape' && event.defaultPrevented) event.stopPropagation();
      }}
    >
      <button
        ref={trigger}
        class="icon-btn"
        type="button"
        aria-label={`More actions for ${name}`}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen(!open)}
      >
        <Icon name="more" />
      </button>
      {open && (
        <div
          ref={(element) => {
            keyboard.current = element;
            menu.current = element;
          }}
          class={`session-menu ${up ? 'open-up' : ''}`}
          role="menu"
          aria-label={`${name} actions`}
        >
          {actions.map(({ label, icon, run }) => (
            <button
              type="button"
              role="menuitem"
              key={label}
              onClick={() => {
                setOpen(false);
                run();
              }}
            >
              <Icon name={icon} />
              {label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
