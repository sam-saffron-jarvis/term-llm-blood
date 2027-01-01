"""Hermetic, timed ask fixture. Uses a real PTY for interactive runs."""
import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time


def delta(text):
    return {'choices':[{'index':0,'delta':{'content':text},'finish_reason':None}]}


def tool(id='r1', name='read_file', arguments='{"path":"latency.csv"}', index=0):
    call = {'index':index, 'id':id, 'type':'function', 'function':{'name':name, 'arguments':arguments}}
    return {'choices':[{'index':0,'delta':{'tool_calls':[call]},'finish_reason':None}]}


def encode(p):
    if isinstance(p,bytes): return p
    if isinstance(p,str): p=delta(p)
    return ('data: '+json.dumps(p,ensure_ascii=False)+'\n\n').encode()


class Ask:
    def __init__(self,args=(),turns=None,gap=.10,start=.08,framing='chunked',split=0,tty=False,
                 cols=80,rows=24,env=None,files=None,stdin=None,question='Summarize latency.',config_suffix='',cwd='.'):
        self.tmp=tempfile.TemporaryDirectory(prefix='ask-stream-')
        self.root=Path(self.tmp.name).resolve()
        workdir=(self.root/cwd).resolve()
        assert workdir.is_relative_to(self.root)
        self.requests=[]
        self.stdout=self.stderr=b''
        self.offset=0
        self.code=None
        self.tty=tty
        self.fds={}
        binary=Path(sys.argv[1]).resolve(strict=True)
        owner=self
        if turns is None: turns=[['Hello ','world']]
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version='HTTP/1.1'
            def log_message(self,*_): pass
            def do_POST(self):
                if self.path!='/v1/chat/completions': return self.send_error(404)
                request=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                n=len(owner.requests);owner.requests.append(request)
                if n>=len(turns): return self.send_error(409)
                t=turns[n]
                if framing=='json':
                    packets=[json.dumps(t,ensure_ascii=False).encode()]
                else:
                    packets=[encode(p) for p in t]
                    if not t or not isinstance(t[-1],bytes):
                        finish='tool_calls' if any(b'"tool_calls"' in p for p in packets) else 'stop'
                        packets.append(encode({'choices':[{'index':0,'delta':{},'finish_reason':finish}]})+b'data: [DONE]\n\n')
                self.close_connection=True
                try:
                    self.send_response(200)
                    self.send_header('Content-Type','application/json' if framing=='json' else 'text/event-stream')
                    if framing=='chunked': self.send_header('Transfer-Encoding','chunked')
                    elif framing!='close': self.send_header('Content-Length',str(sum(map(len,packets))))
                    self.send_header('Connection','close');self.end_headers()
                    for idx,packet in enumerate(packets):
                        time.sleep(start if idx==0 else gap)
                        step=split or max(1,len(packet))
                        for j in range(0,len(packet),step):
                            b=packet[j:j+step]
                            if framing=='chunked': b=f'{len(b):x}\r\n'.encode()+b+b'\r\n'
                            self.wfile.write(b);self.wfile.flush()
                    if framing=='chunked': self.wfile.write(b'0\r\n\r\n')
                except (BrokenPipeError,ConnectionResetError): pass
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        config=self.root/'.config/term-llm';config.mkdir(parents=True)
        (config/'config.yaml').write_text('default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
            f'    model: fixture\n    base_url: http://127.0.0.1:{self.server.server_port}/v1\n'+config_suffix)
        for name,content in (files or {}).items():
            path=(self.root/name).resolve()
            assert path.is_relative_to(self.root)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(content if isinstance(content,bytes) else content.encode())
        workdir.mkdir(parents=True,exist_ok=True)
        child=dict(PATH='/usr/bin:/bin',TERM='xterm-256color',COLORTERM='truecolor',HOME=str(self.root),
                   XDG_CONFIG_HOME=str(config.parent),LC_ALL='C.UTF-8',SHELL='/bin/sh',TERM_LLM_SKIP_UPDATE_CHECK='1')
        child.update(env or {});child={k:v for k,v in child.items() if v is not None}
        argv=[str(binary),'ask',*args]+([] if question is None else [question])
        if tty:
            assert stdin is None
            self.pid,self.fd=pty.fork()
            if self.pid==0:
                try:
                    os.chdir(workdir);self.resize(cols,rows,0);os.execve(binary,argv,child)
                finally: os._exit(127)
            self.fds[self.fd]='stdout'
        else:
            self.proc=subprocess.Popen(argv,cwd=workdir,env=child,start_new_session=True,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            self.pid=self.proc.pid
            self.fd=self.proc.stdout.fileno();self.fds={self.fd:'stdout',self.proc.stderr.fileno():'stderr'}
            if stdin is not None:
                self.proc.stdin.write(stdin if isinstance(stdin,bytes) else stdin.encode());self.proc.stdin.close()
        self.thread=threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True);self.thread.start()
    def __enter__(self): return self
    def __exit__(self,*_):
        if self.code is None:
            try: os.killpg(self.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            if self.tty: os.waitpid(self.pid,0)
            else: self.proc.wait()
        if self.tty: os.close(self.fd)
        else: self.proc.stdout.close();self.proc.stderr.close()
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()
    def resize(self,cols,rows,fd=None):
        fcntl.ioctl(self.fd if fd is None else fd,termios.TIOCSWINSZ,struct.pack('HHHH',rows,cols,0,0))
    def send(self,b): os.write(self.fd,b.encode() if isinstance(b,str) else b)
    def read(self,dt):
        if not self.fds: return
        for fd in select.select(list(self.fds),[],[],dt)[0]:
            try: b=os.read(fd,65536)
            except OSError as ex:
                if ex.errno!=errno.EIO: raise
                b=b''
            if b:
                k=self.fds[fd];setattr(self,k,getattr(self,k)+b)
            else: del self.fds[fd]
    @property
    def text(self):
        self.read(0)
        return re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]','',self.stdout.decode(errors='replace')).replace('\r','')
    def expect(self,text,timeout=4):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            idx=self.text.find(text,self.offset)
            if idx>=0: self.offset=idx+len(text);return
            if not self.fds: break
            self.read(.025)
        raise AssertionError((text,self.text[-900:],self.stderr[-450:]))
    def finish(self,timeout=6):
        end=time.monotonic()+timeout
        while self.code is None and time.monotonic()<end:
            self.read(.025)
            if self.tty:
                pid,status=os.waitpid(self.pid,os.WNOHANG)
                if pid: self.code=os.waitstatus_to_exitcode(status)
            else: self.code=self.proc.poll()
            if not self.fds and self.code is None: time.sleep(.004)
        assert self.code is not None,('still running',self.text[-500:],self.stderr[-450:])
        while self.fds and select.select(list(self.fds),[],[],0)[0]: self.read(0)
        return self.code
