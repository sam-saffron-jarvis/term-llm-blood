import { Icon, type IconName } from './Icon';
import type { InputHTMLAttributes } from 'preact';

type SearchFieldProps = Pick<
  InputHTMLAttributes<HTMLInputElement>,
  'aria-label' | 'value' | 'placeholder' | 'autoFocus' | 'onInput' | 'onKeyDown'
> & { className: string; icon?: IconName };

export function SearchField({ className, icon = 'search', ...input }: SearchFieldProps) {
  return (
    <label class={className}>
      <span class={`${className}-icon`} aria-hidden="true">
        <Icon name={icon} />
      </span>
      <input type="search" {...input} />
    </label>
  );
}
