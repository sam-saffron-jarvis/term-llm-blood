"""Private browser lab. Two real WebRTC audio peers, fake provider, synthetic speech; no cloud call."""
import json,sys,subprocess,tempfile,queue,os
from pathlib import Path
from playwright.sync_api import sync_playwright
from voice_path_fixture import linked

def wait(page,expr):
    for _ in range(140):
        result=page.evaluate(expr)
        if result:return result
        page.wait_for_timeout(65)
    raise AssertionError((page.inner_text('#state'),errors))

with tempfile.TemporaryDirectory() as tmp,linked(sys.argv[1]) as (v,relay),sync_playwright() as p:
    base=Path(tmp);wav=base/'speech.wav'
    subprocess.run(['espeak-ng','-w',wav,'Hello from the local voice test. This is synthetic speech. No microphone was used.'],check=True)
    subprocess.run(['ffmpeg','-loglevel','error','-i',wav,'-ac','1','-ar','48000',base/'mic.wav'],check=True)
    browser=p.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--autoplay-policy=no-user-gesture-required','--disable-background-networking','--use-file-for-fake-audio-capture='+str(base/'mic.wav')],env={'HOME':tmp,'PATH':'/usr/bin:/bin'})
    try:
        ctx=browser.new_context(viewport={'width':820,'height':710});ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(v.url+'/') else r.abort())
        client=ctx.new_page();peer=ctx.new_page();errors=[]
        for page in [client,peer]:
            page.set_default_timeout(10000);page.on('pageerror',lambda e:errors.append(str(e)))
            page.add_init_script('''const RealPC=window.RTCPeerConnection;window.RTCPeerConnection=class extends RealPC{constructor(c){super(c);window.peerConnection=this}};''')
            assert page.goto(v.url+'/live').status==200
        answers=queue.Queue();offers=queue.Queue()
        def signal(data):
            offers.put(json.loads(data)['transport']['sdp']);return answers.get(timeout=12)
        v.answer=signal
        client.fill("#token",v.token)
        try:
            with client.expect_request(lambda r:r.method=="POST",timeout=6000) as sending:
                client.click("#start")
            client.wait_for_timeout(150);offer=offers.get(timeout=2)
        except queue.Empty:raise AssertionError((client.inner_text('#state'),len(v.seen),errors))
        answer=peer.evaluate('''async sdp=>{
            const pc=new RTCPeerConnection({iceServers:[]});
            const stream=await navigator.mediaDevices.getUserMedia({audio:true});pc.addTrack(stream.getAudioTracks()[0],stream);
            pc.ontrack=e=>{document.querySelector('#remote').srcObject=e.streams[0]};
            pc.ondatachannel=e=>{const ch=e.channel;window.out=ch;ch.onopen=()=>ch.send(JSON.stringify({type:'response.output_audio_transcript.done',item_id:'a',transcript:'Local test peer: synthetic speech.'}));};
            await pc.setRemoteDescription({type:'offer',sdp});await pc.setLocalDescription(await pc.createAnswer());
            if(pc.iceGatheringState!=='complete')await new Promise(r=>{pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==='complete')r()};setTimeout(r,2500)});
            return pc.localDescription.sdp;
        }''',offer);answers.put(answer)
        wait(client,"document.querySelector('#state').textContent==='Connected'")
        sample="""async()=>{const items=[...(await peerConnection.getStats()).values()];const r=items.find(s=>s.type==='inbound-rtp'&&s.kind==='audio');return r && r.totalAudioEnergy>0.00001 && r.packetsReceived>=12 ? {packets:r.packetsReceived,energy:r.totalAudioEnergy,connected:peerConnection.connectionState} : false}"""
        for who,page in [('client',client),('peer',peer)]:print(who,wait(page,sample),flush=True)
        wait(client,"document.querySelector('#transcript').textContent.includes('synthetic speech')")
        client.fill('#token','')
        if len(sys.argv)>2:client.screenshot(path=sys.argv[2])
        client.click('#mute');assert client.evaluate('!peerConnection.getSenders()[0].track.enabled')
        client.click('#mute');assert client.evaluate('peerConnection.getSenders()[0].track.enabled')
        with client.expect_response(lambda r:r.request.method=='DELETE') as end:client.click('#stop')
        assert end.value.status==200 and client.evaluate("peerConnection.connectionState==='closed' && document.querySelector('#remote').srcObject===null")
        assert not errors,errors
        status,hist=relay.api("GET","/_proxy/api/requests");assert status==200 and len(hist["requests"])==1 and hist["requests"][0]["path"]=="/live/sessions";print("Blood proxy forwarded signaling only")
        print('2-way WebRTC, synthetic data-channel caption, mute, unmute and hangup PASS')
    finally:browser.close()
