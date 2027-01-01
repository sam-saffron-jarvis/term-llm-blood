#!/usr/bin/env python3
"""Exercise native delegated Zen rebind and revocation in one Blood PTY."""

from contextlib import ExitStack, contextmanager, suppress
import errno
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time


LOCAL_MODEL = 'fixture-local-model'
ZEN_MODEL = 'deepseek-v4-flash'
LOCAL_KEY = 'synthetic-local-provider-key'
ZEN_KEY = 'synthetic-direct-zen-key'
TOKEN = 'synthetic-scoped-proxy-token'
DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/live-zen/'
DELEGATED_CHAT = MOUNT + 'chat/completions'
LOCAL_CHAT = '/v1/chat/completions'
FIRST = 'Local opening prompt.'
SECOND = 'Delegated follow-up prompt.'
DENIED = 'Revoked delegation prompt.'
RECOVERY = 'Local recovery prompt.'
LOCAL_REPLY = 'Local answer.'
ZEN_REPLY = 'Delegated answer.'
RECOVERY_REPLY = 'Recovery answer.'
POLICY_ERROR = 'model is not allowed by proxy discovery allowed_models'
CSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
SGR = re.compile(rb'\x1b\[[0-9;]*m')


def stream(model, answer):
    header = {'id': 'fixture', 'object': 'chat.completion.chunk', 'model': model}
    choices = [({'role': 'assistant', 'content': answer}, None), ({}, 'stop')]
    events = [dict(header, choices=[{'index': 0, 'delta': delta, 'finish_reason': finish}])
              for delta, finish in choices]
    return (''.join(f'data: {json.dumps(event)}\n\n' for event in events)
            + 'data: [DONE]\n\n').encode('ascii')


@contextmanager
def fixture(role, events):
    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def handle_fixture(self):
            raw = b''
            if self.command == 'POST':
                size = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(size) if 0 < size <= 256 * 1024 else b''
            events.append((role, self.command, self.path, self.headers, raw))
            auth = self.headers.get_all('Authorization')
            status, mime, reply = 403, 'application/json', b'{}'
            if role == 'proxy' and auth == [f'Bearer {TOKEN}']:
                if (self.command, self.path) == ('GET', DISCOVERY):
                    # Revoke the exact model on subsequent discovery. A longer
                    # lookalike must not authorize reuse of the previous grant.
                    model = ZEN_MODEL + '-extra' if self.server.revoked.is_set() else ZEN_MODEL
                    reply = json.dumps({'revision': 1, 'providers': [{
                        'id': 'zen', 'family': 'inference',
                        'config': {'allowed_models': [model]},
                        'routes': [{'name': 'zen-live', 'profile': 'zen',
                                    'local_prefix': MOUNT, 'websocket': False}],
                    }]}).encode('ascii')
                    status = 200
                elif (self.command, self.path) == ('POST', DELEGATED_CHAT) and not self.server.revoked.is_set():
                    status, mime, reply = 200, 'text/event-stream', stream(ZEN_MODEL, ZEN_REPLY)
            elif role == 'local' and auth == [f'Bearer {LOCAL_KEY}']:
                if (self.command, self.path) == ('POST', LOCAL_CHAT):
                    answer = RECOVERY_REPLY if RECOVERY.encode() in raw else LOCAL_REPLY
                    status, mime, reply = 200, 'text/event-stream', stream(LOCAL_MODEL, answer)
            with suppress(ConnectionError, TimeoutError):
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(reply)))
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(reply)

        # The direct trap and accidental HTTP proxy connections never forward.
        do_GET = do_POST = do_CONNECT = do_HEAD = handle_fixture

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.revoked = threading.Event()
        worker = threading.Thread(target=server.serve_forever, args=(0.05,))
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}', server.revoked
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def chat(executable, root, env, config):
    master, slave = pty.openpty()
    proc = None
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 120, 0, 0))
        proc = subprocess.Popen(
            [executable, '--config', config, 'chat', '--no-session', '-p', f'local:{LOCAL_MODEL}'],
            cwd=root, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
        )
        os.close(slave)
        slave = None
        yield master, proc
    finally:
        try:
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)


class Terminal:
    def __init__(self, fd):
        self.fd = fd
        self.output = bytearray()

    def send(self, line):
        start = len(self.output)
        os.write(self.fd, line.encode('ascii') + b'\r')
        return start

    def expect(self, start, needles, label, settled=None):
        deadline = time.monotonic() + 8
        while True:
            raw = self.output[start:]
            plain = CSI.sub(b'', raw).decode('utf-8', 'replace')
            if all(needle in plain for needle in needles) and (
                    settled is None or settled.search(SGR.sub(b'', raw))):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                raise AssertionError(f'timeout waiting for {label}')
            if not self.read():
                raise AssertionError(f'PTY closed while waiting for {label}')

    def read(self):
        try:
            chunk = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return False
        self.output.extend(chunk)
        return bool(chunk)

    def turn(self, prompt, answer, model):
        # Require completed assistant metadata, not the model in the busy
        # footer or a partial streaming paint of the answer.
        meta = re.compile(rb'\x1b\[(?!24;)\d+;1H\x1b\[2K' + re.escape(f'{model} · '.encode())
                          + rb'(?:<1ms|\d+[ms])')
        self.expect(self.send(prompt), [answer], 'finished turn', settled=meta)


def check_wire(events):
    expected = [
        ('local', 'POST', LOCAL_CHAT), ('proxy', 'GET', DISCOVERY),
        ('proxy', 'POST', DELEGATED_CHAT), ('proxy', 'GET', DISCOVERY),
        ('local', 'POST', LOCAL_CHAT),
    ]
    assert [event[:3] for event in events] == expected, (
        'unexpected route, alternate POST, retry, or direct fallback'
    )
    bodies = []
    for role, method, _, headers, raw in events:
        key, forbidden = (TOKEN, LOCAL_KEY) if role == 'proxy' else (LOCAL_KEY, TOKEN)
        assert headers.get_all('Authorization') == [f'Bearer {key}'], 'wrong route authentication'
        assert ZEN_KEY not in str(headers) and forbidden not in str(headers), 'foreign route credential'
        assert not any(value.encode() in raw for value in (LOCAL_KEY, ZEN_KEY, TOKEN)), 'key in body'
        if method == 'POST':
            assert headers.get_content_type() == 'application/json', 'wrong inference media type'
            body = json.loads(raw)
            assert body.get('stream') is True and 'input' not in body, 'not streaming Chat Completions'
            assert body.get('model') == (ZEN_MODEL if role == 'proxy' else LOCAL_MODEL), 'wrong model'
            bodies.append([(m['role'], m['content']) for m in body['messages']
                           if m['role'] in ('assistant', 'user')])
    opening = [('user', FIRST)]
    delegated = opening + [('assistant', LOCAL_REPLY), ('user', SECOND)]
    assert bodies == [opening, delegated, delegated + [('assistant', ZEN_REPLY), ('user', RECOVERY)]], (
        'route switch lost context or replayed a failed/slash turn'
    )


def run(source):
    events = []
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='proxy-')))
        local, _ = stack.enter_context(fixture('local', events))
        proxy, revoked = stack.enter_context(fixture('proxy', events))
        trap, _ = stack.enter_context(fixture('trap', events))
        env = dict(TERM='xterm-256color', LC_ALL='C.UTF-8', NO_COLOR='1',
                   TERM_LLM_SKIP_UPDATE_CHECK='1', GIT_CONFIG_NOSYSTEM='1',
                   NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME',
                    'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = trap
        executable = root / 'term-llm'
        shutil.copy2(source, executable)  # Deliberately no provider SDK sibling or PATH entry.
        config = root / 'fixture.yaml'
        config.touch(mode=0o600)
        config.write_text(f'''default_provider: local
provider_discovery: config
tools:
  enabled: []
skills:
  enabled: false
providers:
  local:
    type: openai_compatible
    base_url: {local}/v1
    api_key: {LOCAL_KEY}
    model: {LOCAL_MODEL}
  zen:
    base_url: {trap}/blocked-direct
    api_key: {ZEN_KEY}
    model: big-pickle
    allowed_models: [{ZEN_MODEL}, big-pickle]
  ollama:
    base_url: {trap}/blocked-ollama
    model: fixture-proxied-ollama
proxy:
  url: {proxy}
  token: {TOKEN}
  providers: [zen, ollama]
''', encoding='utf-8')
        with chat(executable, root, env, config) as (fd, proc):
            tty = Terminal(fd)
            tty.expect(0, ['No messages yet'], 'initial composer')
            os.write(fd, b'\x05')  # Show saved assistant metadata, absent during streaming.
            tty.expect(len(tty.output), ['Details on'], 'details toggle')
            tty.turn(FIRST, LOCAL_REPLY, LOCAL_MODEL)
            # A proxy-selected canonical Ollama target has no native delegated
            # transport. It must not use the plain launch-only base instead.
            tty.expect(tty.send('/model ollama:fixture-proxied-ollama'),
                       ['provider has no supported native switch route'], 'proxy policy for Ollama')
            # Go cmdModel opens a picker for bare /model, rather than returning
            # to the composer with a one-line status notice.
            tty.expect(tty.send('/model'), [f'Current model: local:{LOCAL_MODEL}'], 'unchanged route')
            mark = len(tty.output)
            os.write(fd, b'\x1b')
            tty.expect(mark, [LOCAL_MODEL], 'close model picker')
            target = f'zen:{ZEN_MODEL}'
            tty.expect(tty.send(f'/model {target}'), [f'Switched model to {target}'], 'Zen switch')
            assert [event[:3] for event in events] == [('local', 'POST', LOCAL_CHAT)], (
                'switch performed network I/O before the next prompt'
            )
            tty.turn(SECOND, ZEN_REPLY, ZEN_MODEL)
            revoked.set()
            tty.expect(tty.send(DENIED), [f'Error: {POLICY_ERROR}'], 'failed turn after proxy revocation')
            target = f'local:{LOCAL_MODEL}'
            tty.expect(tty.send(f'/model {target}'), [f'Switched model to {target}'],
                       'return to local route')
            tty.turn(RECOVERY, RECOVERY_REPLY, LOCAL_MODEL)
            tty.send('/quit')
            assert proc.wait(timeout=8) == 0, 'chat did not exit cleanly'
            while select.select([fd], [], [], 0)[0] and tty.read():
                pass
            assert not any(secret.encode() in tty.output for secret in (TOKEN, ZEN_KEY, LOCAL_KEY)), (
                'credential displayed in PTY'
            )
        check_wire(events)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/blood-term-llm')
    run(Path(sys.argv[1]))
    print('OK: live delegated route used its exact authenticated mount and failed closed on revocation')
