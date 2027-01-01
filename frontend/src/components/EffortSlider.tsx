import { useState } from 'preact/hooks';

export function EffortSlider({
  efforts,
  effort,
  onChange,
}: {
  efforts: string[];
  effort: string;
  onChange: (effort: string) => void;
}) {
  const selected = Math.max(0, efforts.indexOf(effort));
  const [dragPosition, setDragPosition] = useState<number | null>(null);
  const dragging = dragPosition !== null;
  const position = dragPosition ?? selected;
  const label = efforts[Math.round(position)] || 'Auto';
  const commit = (value: number) => {
    const index = Math.round(value);
    if (index !== selected) onChange(efforts[index]);
  };
  return (
    <div class="effort">
      <div class="runtime-row">
        Effort <span class="runtime-row-value effort-value">{label}</span>
      </div>
      <div
        class="effort-slider"
        data-dragging={dragging}
        style={{ '--effort-position': position / Math.max(1, efforts.length - 1) }}
      >
        <span class="effort-stops" aria-hidden="true">
          {efforts.map((entry) => (
            <i key={entry} />
          ))}
        </span>
        <input
          type="range"
          min={0}
          max={efforts.length - 1}
          step={dragging ? 'any' : 1}
          value={position}
          aria-label="Reasoning effort"
          aria-valuetext={label}
          onPointerDown={(event) => {
            if (event.button === 0) setDragPosition(selected);
          }}
          onPointerUp={(event) => {
            if (!dragging) return;
            setDragPosition(null);
            commit(event.currentTarget.valueAsNumber);
          }}
          onPointerCancel={() => setDragPosition(null)}
          onInput={(event) => {
            if (dragging) setDragPosition(event.currentTarget.valueAsNumber);
          }}
          // Preact compat also sends input events to onChange. Only pointerup commits a drag.
          onChange={(event) => {
            if (!dragging) commit(event.currentTarget.valueAsNumber);
          }}
        />
      </div>
    </div>
  );
}
