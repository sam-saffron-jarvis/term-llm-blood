"""Isolated PTY driver for the native exec selector; no real provider or user config."""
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
import sys
import tempfile
import termios
import threading
import time

ITEMS = [dict(command=c, explanation=e, likelihood=l) for c,e,l in [
    ('wc -l orders.txt', 'Count lines and show the filename.', 10),
    ('wc -l < orders.txt', 'Print only the number of orders.', 8),
    ("awk 'END {print NR}' orders.txt", 'Count records with awk, including an unterminated final line.', 6),
]]
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


class Session:
    def __init__(self, args=(), items=ITEMS, delay=0, cols=80, rows=24, env=None,
                 stdout_pipe=False, info='Counts lines.', rounds=None, help_handler=None):
        self.tmp = tempfile.TemporaryDirectory(prefix='exec-ui-')
        self.root = Path(self.tmp.name)
        self.raw = self.stdout = b''
        self.offset = 0
        self.code = None
        self.requests = []
        self.closed = False
        self.round = 0
        binary = Path(sys.argv[1]).resolve(strict=True)
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_POST(self):
                if self.path != '/v1/chat/completions':
                    self.send_error(404)
                    return
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.requests.append(body)
                message = dict(role='assistant', content=info)
                reason = 'stop'
                if any(t['function']['name'] == 'suggest_commands' for t in body.get('tools') or []):
                    content = items if rounds is None else rounds[min(owner.round, len(rounds)-1)]
                    owner.round += 1
                    call = dict(name='suggest_commands', arguments=json.dumps(dict(suggestions=content), ensure_ascii=False))
                    message = dict(role='assistant', content=None, tool_calls=[dict(id='s1',type='function',function=call)])
                    reason = 'tool_calls'
                elif help_handler is not None:
                    return help_handler(self,body)
                payload = json.dumps(dict(id='t1',object='chat.completion', model='fixture', choices=[
                    dict(index=0,finish_reason=reason,message=message)]),ensure_ascii=False).encode()
                time.sleep(delay)
                try:
                    self.send_response(200)
                    self.send_header('Content-Type','application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError): pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        origin = f'http://127.0.0.1:{self.server.server_port}'
        config = self.root / '.config/term-llm'
        config.mkdir(parents=True)
        (config/'config.yaml').write_text('default_provider: ollama\nproviders:\n  ollama:\n'
            f'    type: openai_compatible\n    base_url: {origin}/v1\n    model: fixture\nexec:\n  suggestions: 3\n')
        (self.root/'orders.txt').write_text('one\ntwo\nthree\nfour\nfive\n')
        child = dict(PATH='/usr/bin:/bin',HOME=str(self.root),XDG_CONFIG_HOME=str(config.parent),
                     TERM='xterm-256color',COLORTERM='truecolor',SHELL='/bin/sh',LC_ALL='C.UTF-8')
        child.update(env or {})
        child = {k:v for k,v in child.items() if v is not None}
        self.out = self.root/'.stdout'
        self.pid,self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(self.root)
                self.resize(cols,rows,fd=0)
                if stdout_pipe:
                    os.dup2(os.open(self.out, os.O_CREAT|os.O_WRONLY, 0o600),1)
                os.execve(binary,[str(binary),'exec',*args,'count lines'],child)
            finally: os._exit(127)
        self.worker = threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True)
        self.worker.start()

    def __enter__(self): return self
    def __exit__(self,*_):
        if self.code is None:
            try: os.killpg(self.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            os.waitpid(self.pid,0)
        os.close(self.fd)
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()
        self.tmp.cleanup()

    def resize(self,cols,rows,fd=None):
        fcntl.ioctl(self.fd if fd is None else fd, termios.TIOCSWINSZ,struct.pack('HHHH',rows,cols,0,0))

    def send(self,key):
        os.write(self.fd,key.encode() if isinstance(key,str) else key)

    def read(self,wait):
        if self.closed or not select.select([self.fd],[],[],wait)[0]: return
        try: data = os.read(self.fd,65536)
        except OSError: data = b''
        self.closed = not data
        self.raw += data

    @property
    def text(self):
        self.read(0)
        return ANSI.sub('',self.raw.decode(errors='replace')).replace('\r','')

    def expect(self,substring,timeout=4):
        end = time.monotonic()+timeout
        while time.monotonic() < end:
            idx = self.text.find(substring,self.offset)
            if idx != -1:
                self.offset = idx+len(substring)
                return
            if self.closed: break
            self.read(.04)
        raise AssertionError(f'missing {substring!r} after {self.offset}: {self.text[-1200:]!r}')

    def finish(self,timeout=4):
        if self.code is not None: return self.code
        end = time.monotonic()+timeout
        while time.monotonic()<end:
            self.read(.02)
            pid, status = os.waitpid(self.pid,os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                while not self.closed and select.select([self.fd],[],[],0)[0]: self.read(0)
                if self.out.exists(): self.stdout = self.out.read_bytes()
                return self.code
            if self.closed: time.sleep(.005)
        raise AssertionError(f'child still running: {self.text[-1000:]!r}')
