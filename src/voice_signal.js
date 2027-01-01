function liveSessionsURL() {
  // Resolve against the page URL, not the origin, to preserve the mount prefix.
  return new URL('./v1/live/sessions', window.location.href);
}

function validLiveID(id) {
  return typeof id === 'string' && /^[A-Za-z0-9_-]+$/.test(id);
}

async function signalLive(token, offer, signal) {
  const sdp = typeof offer === 'string' ? offer : offer?.sdp;
  if (typeof sdp !== 'string' || !sdp.trim()) {
    throw new Error('Missing live SDP offer');
  }

  const response = await fetch(liveSessionsURL(), {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ sdp }),
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    signal,
  });
  if (!response.ok) {
    if (response.body) void response.body.cancel().catch(() => {});
    throw new Error(`Live signaling failed (HTTP ${response.status})`);
  }

  let answer;
  try {
    answer = await response.json();
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error('Invalid live signaling response');
  }
  if (!answer || !validLiveID(answer.live_id) || answer.transport !== 'webrtc' ||
      typeof answer.session_id !== 'string' || !answer.session_id.trim() ||
      typeof answer.sdp !== 'string' || !/^v=0\r?\n/.test(answer.sdp) ||
      !/^m=audio /m.test(answer.sdp) || answer.sdp.includes('\0')) {
    throw new Error('Invalid live signaling response');
  }
  return answer;
}

async function endLive(token, id) {
  if (!validLiveID(id)) return;

  const url = liveSessionsURL();
  url.pathname += `/${id}`;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 3000);
  try {
    const response = await fetch(url, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${token}` },
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      signal: controller.signal,
    });
    if (response.body) void response.body.cancel().catch(() => {});
  } catch {
    // Hangup is local; failure to release server bookkeeping must not block it.
  } finally {
    clearTimeout(timeout);
  }
}
