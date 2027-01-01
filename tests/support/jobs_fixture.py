"""Disposable Jobs client test. No implicit access to the user's API."""
from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlsplit,parse_qs
import subprocess, tempfile,threading,shutil,json
class Jobs:
    def __init__(self,binary):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.binary=self.root/'term-llm';shutil.copy2(binary,self.binary)
        self.jobs=[];self.runs=[];self.events=[];self.reply={'id':'job_1','name':'demo'};self.requests=[];self.status=200
        self.env=dict(HOME=str(self.root),XDG_CONFIG_HOME=str(self.root/'.config'),PATH='/usr/bin:/bin',TERM_LLM_SKIP_UPDATE_CHECK='1',TERM_LLM_JOBS_TOKEN='example-token')
        f=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                raw=self.rfile.read(int(self.headers.get('Content-Length',0)))
                f.requests.append(dict(method=self.command,path=self.path,body=json.loads(raw) if raw else None,headers={k.lower():v for k,v in self.headers.items()}))
                url=urlsplit(self.path);q=parse_qs(url.query);o=int(q.get('offset',[0])[0]);n=int(q.get('limit',[500])[0]);r=f.reply
                if self.command=='GET':
                    if url.path.endswith('/v2/jobs'):r={'data':f.jobs[o:o+n]}
                    if url.path.endswith('/v2/runs'):r={'data':[v for v in f.runs if 'job_id' not in q or v['job_id']==q['job_id'][0]][o:o+n]}
                    if url.path.endswith('/events'):r={'data':f.events[o:o+n]}
                body=json.dumps(r).encode();self.send_response(f.status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            do_POST=do_DELETE=do_PATCH=do_GET
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.url='http://127.0.0.1:%d/ui'%self.server.server_port;self.env['TERM_LLM_JOBS_SERVER']=self.url
    def __enter__(self):threading.Thread(target=lambda:self.server.serve_forever(.02),daemon=True).start();return self
    def __exit__(self,*args):self.server.shutdown();self.server.server_close();self.temp.cleanup()
    def run(self,*args,stdin='',env=None):
        return subprocess.run([self.binary,'jobs',*args],env={**self.env,**(env or {})},cwd=self.root,text=True,input=stdin,capture_output=True,timeout=7)
