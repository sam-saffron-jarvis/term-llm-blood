const el=id=>document.getElementById(id),remote=el('remote'),state=el('state');
let current=null;
function shutdown(label='Ended'){
 const c=current;if(!c)return;current=null;c.ctrl.abort();clearTimeout(c.timeout);
 c.stream?.getTracks().forEach(t=>t.stop());c.pc?.close();c.cleanup?.();remote.srcObject=null;
 if(c.id)void endLive(c.key,c.id).catch(()=>{});
 el('meter').value=0;el('start').disabled=false;el('stop').disabled=el('mute').disabled=true;el('mute').textContent='Mute';state.textContent=label;
}
el('start').onclick=async()=>{
 if(current)return;
 const key=el('token').value.trim();if(!key){state.textContent='Enter server token';return;}
 const c=current={key,ctrl:new AbortController()};el('start').disabled=true;el('stop').disabled=false;
 el('transcript').replaceChildren();state.textContent='Requesting microphone';
 try{
  const stream=await navigator.mediaDevices.getUserMedia({audio:true,video:false});
  if(c!==current){stream.getTracks().forEach(t=>t.stop());return;}
  c.stream=stream;el('mute').disabled=false;c.cleanup=watchLevel(stream,el('meter'));
  state.textContent='Connecting';c.timeout=setTimeout(()=>{if(current===c)shutdown('Connection timed out')},30000);
  const {pc,offer}=await openPeer(stream,remote,s=>{if(current!==c)return;
    if(s==='connected'){clearTimeout(c.timeout);state.textContent='Connected'}
    if(s==='disconnected')state.textContent='Reconnecting';
    if(s==='failed'||s==='closed')shutdown('Disconnected');
  },e=>{if(current===c)showEvent(e,el('transcript'))});
  if(c!==current){pc.close();return;}c.pc=pc;
  const answer=await signalLive(key,offer,c.ctrl.signal);if(current!==c){await endLive(key,answer.live_id);return;}
  c.id=answer.live_id;await pc.setRemoteDescription({type:'answer',sdp:answer.sdp});
 }catch(e){if(current===c)shutdown(e.name==='NotAllowedError'?'Microphone blocked':'Could not connect');}
};
el('mute').onclick=()=>{const t=current?.stream?.getAudioTracks()[0];if(t){t.enabled=!t.enabled;el('mute').textContent=t.enabled?'Mute':'Unmute'}};
el('stop').onclick=()=>shutdown();window.addEventListener('pagehide',()=>{shutdown();el('token').value='';});
