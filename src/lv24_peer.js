async function openPeer(stream, remote, onState, onEvent) {
  const pc = new RTCPeerConnection({ iceServers: [] });
  let remoteStream;
  try {
    pc.addEventListener('connectionstatechange', () => {
      onState(pc.connectionState);
    });
    pc.addEventListener('track', ({ track, streams }) => {
      if (track.kind !== 'audio') return;
      remoteStream = streams[0] || remoteStream || new MediaStream();
      if (!streams.length && !remoteStream.getTracks().includes(track)) {
        remoteStream.addTrack(track);
      }
      remote.autoplay = true;
      remote.srcObject = remoteStream;
    });
    for (const track of stream.getAudioTracks()) {
      pc.addTrack(track, stream);
    }
    const channel = pc.createDataChannel('oai-events');
    channel.addEventListener('message', ({ data }) => {
      if (typeof data !== 'string') return;
      let event;
      try {
        event = JSON.parse(data);
      } catch {
        return;
      }
      if (event && typeof event === 'object' && !Array.isArray(event)) {
        onEvent(event);
      }
    });

    await pc.setLocalDescription(await pc.createOffer());
    if (pc.iceGatheringState !== 'complete') {
      await new Promise((resolve) => {
        const finish = () => {
          clearTimeout(timer);
          pc.removeEventListener('icegatheringstatechange', check);
          resolve();
        };
        const check = () => {
          if (pc.iceGatheringState === 'complete') finish();
        };
        const timer = setTimeout(finish, 2000);
        pc.addEventListener('icegatheringstatechange', check);
        check();
      });
    }
    const offer = pc.localDescription?.sdp;
    if (!offer) throw new Error('WebRTC did not produce an SDP offer');
    return { pc, offer, channel };
  } catch (error) {
    pc.close();
    if (remoteStream && remote.srcObject === remoteStream) remote.srcObject = null;
    throw error;
  }
}
