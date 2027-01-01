import { fireEvent, render, screen } from '@testing-library/preact';
import { describe, expect, it, vi } from 'vitest';
import { SearchField } from './FormFields';
import { ToggleSwitch } from './ToggleSwitch';

describe('form markup primitives', () => {
  it('shares the accessible switch markup between settings and MCP controls', () => {
    const change = vi.fn();
    const { container } = render(
      <label>
        Show archived sessions
        <ToggleSwitch checked={false} onChange={change} />
      </label>,
    );
    const checkbox = screen.getByRole('checkbox', { name: 'Show archived sessions' });
    expect(container.querySelector('.toggle-switch-input + .toggle-switch-track')).toBeVisible();
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(change).toHaveBeenCalledOnce();
  });

  it('retains search icon variants, classes and input/keyboard handlers', () => {
    const input = vi.fn();
    const key = vi.fn((event: KeyboardEvent) => {
      if (event.key === 'Escape') event.preventDefault();
    });
    const { container } = render(
      <SearchField
        className="mcp-server-search"
        icon="text-search"
        aria-label="Filter MCP servers"
        value=""
        placeholder="Filter servers…"
        onInput={input}
        onKeyDown={key}
      />,
    );
    const field = screen.getByRole('searchbox', { name: 'Filter MCP servers' });
    expect(
      container.querySelector('label.mcp-server-search > span.mcp-server-search-icon + input'),
    ).toBe(field);
    expect(container.querySelector('svg')).toHaveAttribute('data-icon', 'text-search');
    expect(container.querySelector('use')?.getAttribute('href')).toMatch(/#text-search$/);
    fireEvent.input(field, { target: { value: 'git' } });
    expect(input).toHaveBeenCalledOnce();
    expect(fireEvent.keyDown(field, { key: 'Escape' })).toBe(false);
    expect(key).toHaveBeenCalledOnce();
  });
});
