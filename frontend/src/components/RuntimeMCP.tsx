import { useEffect } from 'preact/hooks';
import { useStore } from '../app/context';
import { mcpServerMeta, pageToolsMeta, pageToolsName } from './mcp/mcp-format';
import { ToggleSwitch } from './ToggleSwitch';
import { runtimeRowKey } from './runtime-row-key';

function ServerSwitch({
  index,
  name,
  meta,
  checked,
  disabled,
  onToggle,
}: {
  index: number;
  name: string;
  meta: string;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  const numberKey = runtimeRowKey(index, disabled);
  return (
    <label class="runtime-row" data-number-key={numberKey}>
      <span class="runtime-row-label">
        {name}
        {meta && <small title={meta}>{meta}</small>}
      </span>
      {/* Rendered even when empty so rows keep their layout while a toggle is pending. */}
      <span class="runtime-row-value runtime-row-key" aria-hidden="true">
        {numberKey}
      </span>
      <ToggleSwitch
        aria-label={`${checked ? 'Disable' : 'Enable'} ${name}`}
        checked={checked}
        disabled={disabled}
        onChange={onToggle}
      />
    </label>
  );
}

export function RuntimeMCP() {
  const store = useStore();
  useEffect(() => void store.loadMCP(), [store]);
  const { servers, enabled, loading, pending, error } = store.mcp.value;
  const pageTools = store.pageToolsAllowed.value && store.webMCP.available.value;
  const linked = store.linkedDevicesMode.value;
  const locked = loading || store.streaming.value;
  const message =
    error ||
    (loading
      ? 'Loading…'
      : !servers.length && !pageTools
        ? linked
          ? 'No servers shared by the host'
          : 'No MCP servers yet'
        : '');
  return (
    <>
      {pageTools && (
        <ServerSwitch
          index={0}
          name={pageToolsName(store.webMCP.providerName.value)}
          meta={pageToolsMeta(store.webMCP.tools.value.length)}
          checked={store.webMCPEnabled.value}
          disabled={locked || Boolean(pending)}
          onToggle={() => store.setWebMCPEnabled(!store.webMCPEnabled.value)}
        />
      )}
      {servers.map((server, index) => (
        <ServerSwitch
          key={server.name}
          index={index + Number(pageTools)}
          name={server.name}
          meta={linked ? '' : mcpServerMeta(server)}
          checked={enabled.includes(server.name)}
          disabled={locked || Boolean(pending && pending !== server.name)}
          onToggle={() => void store.toggleMCP(server.name)}
        />
      ))}
      {message && (
        <div class="runtime-empty" role="status">
          {message}
        </div>
      )}
    </>
  );
}
