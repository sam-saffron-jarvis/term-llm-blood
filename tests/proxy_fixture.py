"""Standalone loopback operator/caller example. All state and tokens are synthetic."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import http.client,subprocess as sp,json,threading,tempfile,shutil,socket,secrets,time

class Proxy:
    def __init__(self,binary,flags=(),meter=False):
        self.flags=list(flags);self.meter=meter
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.bin=shutil.copy2(Path(binary).absolute(),self.root/'term-llm')
        self.env=dict(PATH='/usr/bin:/bin',HOME=self.tmp.name,TERM_LLM_SKIP_UPDATE_CHECK='1',TERM_LLM_OFFLINE='1',XDG_DATA_HOME=self.tmp.name+'/data')
        self.admin=secrets.token_hex(32);self.key=secrets.token_hex(28);self.seen=[];self.proc=None
        self.gate=threading.Event();self.gate.set()
        class Up(BaseHTTPRequestHandler):
            def log_message(inst,*args):pass
            def do_GET(inst):
                raw=inst.rfile.read(int(inst.headers.get('Content-Length',0)))
                self.seen.append((inst.command,inst.path,dict(inst.headers),raw))
                if inst.headers.get('Authorization')!='Bearer '+self.key:return inst.send_error(401)
                obj=json.loads(raw) if raw else {}
                if obj.get('stream'):
                    inst.send_response(200);inst.send_header('Content-Type','text/event-stream');inst.end_headers()
                    inst.wfile.write(b'data: hello\n\n');inst.wfile.flush();self.gate.wait(4)
                    inst.wfile.write(b'data: [DONE]\n\n');return
                inst.send_response(200);inst.send_header('Content-Type','application/json');inst.end_headers()
                inst.wfile.write(json.dumps({'echo':obj} if raw else {'data':[{'id':'tiny'}]}).encode())
            do_POST=do_GET
        self.up=ThreadingHTTPServer(('127.0.0.1',0),Up)
        threading.Thread(target=lambda:self.up.serve_forever(.02),daemon=True).start()
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));self.port=sock.getsockname()[1]
        self.url=f'http://127.0.0.1:{self.port}'
        def put(name,content):
            path=self.root/name;path.write_text(content);path.chmod(0o600);return path
        self.af=put('admin',self.admin);kf=put('key',self.key)
        self.cfg=put('operator.yaml',f'''providers:
  openai: {{label: Local}}
secrets:
  llm: {{file: "{kf}"}}
routes:
  - name: local
    provider: openai
    profile: openai
    local_prefix: /local/
    upstream: http://127.0.0.1:{self.up.server_port}/v1
    allow_insecure_http: true
    enabled: true
    caller_auth: {{header: Authorization, prefix: "Bearer "}}
    set_headers:
      Authorization: {{secret: llm, prefix: "Bearer "}}
    allow: ["GET =/models", "POST =/chat/completions"]
''')
    def start(self):
        assert not self.proc
        if self.meter and '    usage:' not in self.cfg.read_text():
            self.cfg.write_text(self.cfg.read_text().replace('    enabled: true','    usage: auto\n    enabled: true'))
        auth=[] if '--auth' in self.flags else ['--auth','bearer']
        self.proc=sp.Popen([self.bin,'serve','proxy','--port',str(self.port),*auth,'--admin-token-file',self.af,'--config',self.cfg,'--state-dir',self.root/'state',*self.flags],cwd=self.root,env=self.env,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.STDOUT)
        for _ in range(150):
            if self.proc.poll()!=None:raise RuntimeError(self.proc.stdout.read()[:520])
            try:
                if self.api('GET','/healthz',token='')[0]==200:return
            except OSError:pass
            time.sleep(.035)
        raise RuntimeError('proxy not ready')
    def stop(self):
        if self.proc:
            self.proc.terminate();self.proc.wait(timeout=6);self.proc.stdout.close();self.proc=None
    def __enter__(self):
        try:self.start();return self
        except BaseException:self.__exit__();raise
    def __exit__(self,*args):
        self.gate.set();self.stop();self.up.shutdown();self.up.server_close();self.tmp.cleanup()
    def cli(self,*args):
        return sp.run([self.bin,'serve','proxy',*args],cwd=self.root,env=self.env,stdin=sp.DEVNULL,capture_output=True,text=True,timeout=6)
    def api(self,method,path,body=None,token=None):
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        headers={'Content-Type':'application/json'}
        if token is None:token=self.admin
        if token:headers['Authorization']='Bearer '+token
        try:
            c.request(method,path,None if body is None else json.dumps(body),headers);r=c.getresponse();data=r.read().decode()
            return r.status,json.loads(data) if data.startswith('{') else data
        finally:c.close()
    def state(self):
        status,obj=self.api('GET','/_proxy/api/state');assert status==200,status;return obj
    def issue(self,name='demo',providers=None):
        status,obj=self.api('POST','/_proxy/api/callers',{'name':name,'revision':self.state()['revision'],'providers':providers if providers is not None else ['openai']});assert status==201,(status,obj);return obj
    def discovery(self,token):
        status,obj=self.api('GET','/_proxy/client/v2/providers',token=token);assert status==200,status;return obj
