function watchLevel(stream, meter) {
  let context, source, analyser, frame;
  let stopped = false;

  function cleanup() {
    if (stopped) return;
    stopped = true;
    if (frame !== undefined && typeof globalThis.cancelAnimationFrame === 'function') {
      globalThis.cancelAnimationFrame(frame);
    }
    if (source) source.disconnect();
    if (meter) meter.value = 0;
    if (context && typeof context.close === 'function') {
      try { Promise.resolve(context.close()).catch(() => {}); } catch (_) {}
    }
  }

  if (!meter) return cleanup;
  meter.max = 1;
  meter.value = 0;
  if (!meter.getAttribute('aria-label') && !meter.getAttribute('aria-labelledby') &&
      !meter.labels?.length) {
    meter.setAttribute('aria-label', 'Microphone level');
  }

  const AudioContext = globalThis.AudioContext || globalThis.webkitAudioContext;
  if (!stream || typeof AudioContext !== 'function' ||
      typeof globalThis.requestAnimationFrame !== 'function') return cleanup;

  try {
    context = new AudioContext();
    analyser = context.createAnalyser();
    const useFloat = typeof analyser.getFloatTimeDomainData === 'function';
    if (!useFloat && typeof analyser.getByteTimeDomainData !== 'function') {
      cleanup();
      return cleanup;
    }
    const samples = useFloat ? new Float32Array(analyser.fftSize) : new Uint8Array(analyser.fftSize);
    source = context.createMediaStreamSource(stream);
    // The analyser needs no output connection. Never route the mic to playback.
    source.connect(analyser);

    function update() {
      frame = undefined;
      if (stopped) return;
      try {
        if (useFloat) analyser.getFloatTimeDomainData(samples);
        else analyser.getByteTimeDomainData(samples);
        let sum = 0;
        for (const sample of samples) {
          const amplitude = useFloat ? sample : (sample - 128) / 128;
          sum += amplitude * amplitude;
        }
        meter.value = Math.min(1, Math.sqrt(sum / samples.length) || 0);
        frame = globalThis.requestAnimationFrame(update);
      } catch (_) {
        cleanup();
      }
    }

    if (context.state === 'suspended' && typeof context.resume === 'function') {
      Promise.resolve(context.resume()).catch(() => {});
    }
    frame = globalThis.requestAnimationFrame(update);
  } catch (_) {
    cleanup();
  }
  return cleanup;
}
