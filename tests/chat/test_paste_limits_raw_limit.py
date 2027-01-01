#!/usr/bin/env python3
"""Candidate-only PTY regression: a closing delimiter costs no payload bytes."""

import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import select
import signal
import struct
import sys
import tempfile
import termios
import threading
import time


LIMIT = 131072
TAIL = 'π界🙂 RAW_LIMIT_END'.encode()
REPLY = 'RAW_LIMIT_REPLY'
FOOTER = b'\x1b[24;1H\x1b[2K'


class Terminal:
    def __init__(self, fd):
        self.fd = fd
        self.output = bytearray()
        self.closed = False
        os.set_blocking(fd, False)

    def pump(self, deadline, pending=b''):
        readable, writable, _ = select.select(
            [] if self.closed else [self.fd], [self.fd] if pending else [], [],
            max(0, min(.05, deadline - time.monotonic())),
        )
        if readable:
            try:
                chunk = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b''
            self.closed = not chunk
            self.output.extend(chunk)
            assert len(self.output) < 1 << 20, 'unexpected PTY output volume'
        if writable and not self.closed:
            try:
                return pending[os.write(self.fd, pending[:4096]):]
            except BlockingIOError:
                pass
        return pending

    def send(self, data):
        deadline = time.monotonic() + 12
        pending = memoryview(data)
        while pending:
            assert not self.closed and time.monotonic() < deadline, 'PTY write stalled'
            pending = self.pump(deadline, pending)

    def wait_for(self, condition, label):
        deadline = time.monotonic() + 8
        while not condition():
            assert not self.closed and time.monotonic() < deadline, label
            self.pump(deadline)


def test_raw_limit(binary):
    # Start the final marker on its own line, so its paint is not split by wrap.
    payload = b'x' * (LIMIT - len(TAIL) - 1) + b'\n' + TAIL
    assert len(payload) == LIMIT
    requests = []

    class Peer(http.server.BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != '/v1/chat/completions':
                self.send_error(404)
                return
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 1 << 20:
                self.send_error(400)
                return
            requests.append(json.loads(self.rfile.read(length)))
            events = [
                {'choices': [{'index': 0, 'delta': {'content': REPLY}, 'finish_reason': None}]},
                {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
            ]
            body = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events)
            body = (body + 'data: [DONE]\n\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with tempfile.TemporaryDirectory(prefix='a37-raw-') as directory, \
            http.server.HTTPServer(('127.0.0.1', 0), Peer) as server:
        root = Path(directory)
        env = dict(PATH='/usr/bin:/bin', LC_ALL='C.UTF-8', TERM='xterm-256color',
                   HOME=directory, NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for name, folder in [('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'),
                             ('XDG_CACHE_HOME', 'cache'), ('XDG_STATE_HOME', 'state'),
                             ('XDG_RUNTIME_DIR', 'run'), ('TMPDIR', 'tmp')]:
            path = root / folder
            path.mkdir()
            env[name] = str(path)
        config = root / 'config' / 'term-llm'
        config.mkdir()
        (config / 'config.yaml').write_text(
            'default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
            f'    model: fixture\n    base_url: http://127.0.0.1:{server.server_port}/v1\n',
            encoding='utf-8',
        )
        args = [str(binary), 'chat', '--no-session', '--provider', 'ollama:fixture',
                '--tools', 'none', '--approval', 'prompt']
        pid, fd = pty.fork()
        if pid == 0:
            try:
                server.server_close()
                os.chdir(root)
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
                os.execve(binary, args, env)
            finally:
                os._exit(127)

        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05},
                                  daemon=True)
        reaped = False
        try:
            worker.start()
            tty = Terminal(fd)
            tty.wait_for(lambda: b'\x1b[?2004h' in tty.output and FOOTER in tty.output,
                         'no initial bracketed-paste mode and chat paint')
            tty.send(b'\x1b[200~' + payload + b'\x1b[201~')
            tty.wait_for(lambda: TAIL in tty.output, 'exact-limit draft tail was not painted')
            deadline = time.monotonic() + .25
            while time.monotonic() < deadline:
                assert not requests and not tty.closed, 'paste submitted or closed chat before Enter'
                tty.pump(deadline)
            assert not requests, 'paste submitted before Enter'

            turn_start = len(tty.output)
            tty.send(b'\r')
            tty.wait_for(lambda: requests, 'no loopback request after Enter')
            users = [msg['content'] for msg in requests[0]['messages'] if msg['role'] == 'user']
            assert len(users) == 1, ('user message count', len(users))
            actual = users[0].encode()
            assert actual == payload, ('payload byte count', len(actual), 'expected', LIMIT,
                                       'tail intact', actual.endswith(TAIL))

            tty.wait_for(lambda: tty.output.find(REPLY.encode(), turn_start) >= 0,
                         'loopback reply was not painted')

            def idle():
                at = tty.output.rfind(FOOTER, turn_start)
                if at < 0:
                    return False
                footer, _, cursor = tty.output[at + len(FOOTER):].partition(b'\x1b[')
                return (b'fixture' in footer and b'Thinking' not in footer
                        and b'Responding' not in footer and b'\x1b[?25h' in cursor)

            tty.wait_for(idle, 'composer did not return to idle after reply')
            tty.send(b'/quit\r')
            deadline = time.monotonic() + 5
            while True:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    reaped = True
                    assert os.waitstatus_to_exitcode(status) == 0, ('chat exit status', status)
                    break
                assert time.monotonic() < deadline, 'chat did not quit'
                tty.pump(deadline)
            assert len(requests) == 1, ('request count', len(requests))
        finally:
            try:
                if not reaped:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(pid, 0)
            finally:
                os.close(fd)
                if worker.ident is not None:
                    server.shutdown()
                    worker.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: python3 -B tests/chat/test_paste_limits_raw_limit.py /absolute/candidate')
    test_raw_limit(Path(sys.argv[1]))
    print('OK: exact 131072-byte paste rendered and sent unchanged after Enter')
