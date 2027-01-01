import { ULTRAFAST_TIER } from '../domain/runtime';
import { Icon } from './Icon';

export function SpeedBolts({ tier }: { tier: string }) {
  return (
    <span class="speed-bolts" data-speed={tier} aria-hidden="true">
      <Icon name="bolt" />
      {tier === ULTRAFAST_TIER && <Icon name="bolt" />}
    </span>
  );
}
