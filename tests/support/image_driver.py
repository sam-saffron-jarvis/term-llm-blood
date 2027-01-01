"""Synthetic ChatGPT image proxy. Only a temporary HOME, loopback, fake user data."""
import base64, fcntl, http.server, json, os, pty, struct, subprocess, sys, tempfile, termios, threading, zlib
from pathlib import Path


def make_png(w=4,h=4):
    def chunk(kind, data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    rows=b''.join(b'\0'+bytes((x*21+y*9+i*71)%256 for x in range(w) for i in range(3)) for y in range(h))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b'')

PNG=make_png()
GIF=b'GIF89a\x01\x00\x01\x00\x80\x00\x00\0\0\0\xff\xff\xff'+b''.join(
    b'!\xf9\x04\x00\x14\0\0\0,\0\0\0\0\x01\0\x01\0\0\x02\x02'+bytes([v,1,0]) for v in (68,76))+b';'
DISCOVERY={'revision':1,'providers':[{'id':'chatgpt','family':'inference','routes':[
    {'name':'chatgpt','profile':'chatgpt','local_prefix':'/fixture/chatgpt/','websocket':True}]}]}


class Image:
    token = "fake-test-only"
    def __enter__(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='blood-image-')
        self.root=Path(self.tmp.name); self.config=self.root/'fixture.yaml'
        self.gets=[];self.posts=[];self.paths=[];self.headers=[]
        self.status=200;self.data=PNG;self.raw=None;self.delay=0;self.discovery=json.dumps(DISCOVERY).encode()
        self.finished=threading.Event()
        class Fake(http.server.BaseHTTPRequestHandler):
            def log_message(s,*args):pass
            def send(s,status,data):
                try:
                    s.send_response(status);s.send_header('Content-Type','application/json')
                    s.send_header('Content-Length',str(len(data)));s.end_headers();s.wfile.write(data)
                except (ConnectionResetError,BrokenPipeError): pass
            def do_GET(s):
                self.gets.append(s.path)
                if s.path!='/_proxy/client/v2/providers':return s.send(404,b'{}')
                if s.headers.get('Authorization')!='Bearer '+self.token:return s.send(401,b'{}')
                s.send(200,self.discovery)
            def do_POST(s):
                self.paths.append(s.path);self.headers.append(dict((k.lower(),v) for k,v in s.headers.items()))
                body=s.rfile.read(int(s.headers.get('Content-Length',0)));self.posts.append(json.loads(body))
                if self.finished.wait(self.delay):return
                reply=self.raw if self.raw is not None else json.dumps({'data':[{'b64_json':base64.b64encode(self.data).decode()}]}).encode()
                s.send(self.status,reply)
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Fake)
        self.thread=threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True);self.thread.start()
        self.config.write_text(f'proxy:\n  url: http://127.0.0.1:{self.server.server_port}\n  token: {self.token}\n  providers: [chatgpt]\nimage:\n  provider: chatgpt\n  chatgpt:\n    model: gpt-image-2.5-flare\n')
        self.config.chmod(0o600)
        return self
    def __exit__(self,*exc):
        self.finished.set();self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()
    def run(self,*args,stdin=b'',env=None,tty=False,timeout=8,cols=80,rows=24):
        cmd=[str(Path(sys.argv[1]).resolve()),'image',*map(str,args)]
        home=dict(HOME=str(self.root),XDG_CONFIG_HOME=str(self.root/'.config'),TERM_LLM_CONFIG=str(self.config),
                  TERM='xterm-256color',LC_ALL='C.UTF-8',PATH='/usr/bin:/bin')
        home.update(env or {})
        if not tty:return subprocess.run(cmd,env=home,cwd=self.root,input=stdin,capture_output=True,timeout=timeout)
        outs=[bytearray(),bytearray()];pairs=[];threads=[]
        def drain(fd,target):
            try:
                while chunk:=os.read(fd,65536):target.extend(chunk)
            except OSError:pass
            finally:os.close(fd)
        try:
            for buf in outs:
                master,slave=pty.openpty();pairs.append((master,slave))
                fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',rows,cols,0,0))
                t=threading.Thread(target=drain,args=(master,buf),daemon=True);t.start();threads.append(t)
            p=subprocess.run(cmd,cwd=self.root,env=home,input=stdin,stdout=pairs[0][1],stderr=pairs[1][1],timeout=timeout)
        finally:
            for _,slave in pairs:os.close(slave)
            for t in threads:t.join(2)
        return subprocess.CompletedProcess(cmd,p.returncode,*map(bytes,outs))
