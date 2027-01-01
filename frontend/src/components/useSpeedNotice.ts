import { useEffect, useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import { speedTierName, type EffectiveRuntime } from '../domain/runtime';

export function useSpeedNotice({ providerID, model, speedTier, fixedTier }: EffectiveRuntime) {
  const preferredTier = useStore().runtime.preferredSpeedTier.value;
  const [notice, setNotice] = useState('');
  const modelID = model?.id || '';
  const key = modelID ? `${providerID}:${modelID}` : '';
  const previous = useRef(key);
  useEffect(() => {
    if (!key || key === previous.current) return;
    const changedModel = Boolean(previous.current);
    previous.current = key;
    setNotice(
      changedModel && !fixedTier && preferredTier && preferredTier !== speedTier
        ? `${speedTierName(preferredTier)} isn't available for ${modelID}, so speed fell back to ${speedTierName(speedTier)}.`
        : '',
    );
  }, [preferredTier, fixedTier, modelID, key, speedTier]);
  return { notice, clearNotice: () => setNotice('') };
}
