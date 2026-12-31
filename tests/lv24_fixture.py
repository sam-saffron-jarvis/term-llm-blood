import http.server,json,threading,time,secrets
from pathlib import Path
from web_fixture import Web
SDP='v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n'
class Voice:
    def __init__(self,binary,model='gpt-live-1',enabled=True,auth=True,base='/ui',delay=0,mode='ok',endpoint=None,key=None):
        self.key=key or secrets.token_hex(24);self.token=secrets.token_hex(26);self.base=base
        self.seen=[];self.mode=mode;self.delay=delay;self.answer=lambda raw:SDP
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(inst,*a):pass
            def do_POST(inst):
                raw=inst.rfile.read(int(inst.headers['content-length']));self.seen.append((inst.path,dict(inst.headers),raw))
                if inst.headers.get('authorization')!='Bearer '+self.key:return inst.send_error(401)
                if self.delay:time.sleep(self.delay)
                if self.mode=='busy':return inst.send_error(429)
                data=self.answer(raw) if self.mode=='ok' else 'unavailable'
                multipart=inst.path.endswith('/realtime/calls')
                if not multipart:data=json.dumps({'session':{'id':'sess_fixture'},'transport':{'type':'webrtc','sdp':data}})
                inst.send_response(201);inst.send_header('Content-Type','application/sdp' if multipart else 'application/json')
                inst.send_header('Location','/v1/realtime/calls/rtc_123');inst.end_headers();inst.wfile.write(data.encode())
        self.up=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.w=Web(binary,'--base-path',base,auth=auth)
        if auth:self.w.env['TERM_LLM_SERVE_TOKEN']=self.token
        self.endpoint=endpoint or f'http://127.0.0.1:{self.up.server_port}/v1'
        f=Path(self.w.env['TERM_LLM_CONFIG']);f.write_text(f.read_text()+f'''live:
  enabled: {str(enabled).lower()}
  provider: openai
  openai:
    model: {model}
    voice: marin
    base_url: "{self.endpoint}"
    api_key: "{self.key}"
''');f.chmod(0o600)
    def __enter__(self):
        threading.Thread(target=self.up.serve_forever,args=(.02,),daemon=True).start()
        try:self.w.start();self.url=f'http://127.0.0.1:{self.w.port}{self.base}';return self
        except BaseException:self.__exit__();raise
    def __exit__(self,*a):self.w.__exit__();self.up.shutdown();self.up.server_close()
    def call(self,method,path,body=None,auth=True):
        headers={'Content-Type':'application/json'}
        if auth:headers['Authorization']='Bearer '+self.token
        status,_,raw=self.w.request(method,self.base+path,json.dumps(body).encode() if body is not None else b'',headers)
        try:return status,json.loads(raw)
        except ValueError:return status,raw.decode()
