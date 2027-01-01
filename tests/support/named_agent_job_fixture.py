"""Real jobs CLI + serve with a gated, loopback-only provider and a private home.

The synthetic installed profile uses Go’s canonical schema and disables
automatic primary workspace negotiation (`workspace: none`). It relies on the
explicit read-only `read_dir` in the job. Random evidence never goes into the
provider prompt or a synthetic tool response:
the provider must receive it in a correctly paired real read result first.
"""

import http.client
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time

from web_agent_fixture import (
    AGENT, MODEL, READ_FILE, READ_ID, READ_PROMPT, SYSTEM,
    Fixture as WebAgentFixture, _sse, last_user, receipt, text_content, tool_call, tool_names,
)

READ_ARGS = {'path': READ_FILE}
ACTIVE = {'queued', 'claimed', 'running', 'cancel_requested'}
READ_USAGE = (13, 5)
FINAL_USAGE = (23, 9)


def _stream(reply, index):
    parts = tuple(_sse(reply, index))
    usage = FINAL_USAGE if isinstance(reply, str) else READ_USAGE
    chunk = json.loads(parts[0][len(b'data: '):])
    chunk.update(choices=[], usage=dict(prompt_tokens=usage[0], completion_tokens=usage[1],
                                       total_tokens=sum(usage)))
    return (*parts[:-1], b'data: ' + json.dumps(chunk).encode() + b'\n\n', parts[-1])


class Fixture(WebAgentFixture):
    """Use `hold='before_read'` or `'after_read'` to hold one provider response.

    `wait_held()` guarantees the selected request passed provider validation.
    `release()` continues it; `wait_disconnected()` observes client cancellation
    without releasing it. After completion another hold can be armed. `stop()`
    and `start()` preserve the disposable home and jobs database for restart.
    """

    def __init__(self, binary, *, hold=None, go=False, config_extra='', autostart=True,
                 enabled=('read_file',), extra=(), reply=None):
        super().__init__(enabled=enabled, config_extra=config_extra, reply=reply)
        self.binary = Path(binary)
        assert self.binary.is_absolute() and self.binary.is_file(), 'use an absolute executable path'
        self._go = go
        self._extra = tuple(extra)
        self._autostart = autostart
        self.p = None
        self._groups = []
        self._held = threading.Event()
        self._released = threading.Event()
        self._disconnected = threading.Event()
        self._hold_done = threading.Event()
        self.arm(hold)

    def arm(self, hold):
        assert hold in {None, 'before_read', 'after_read'}, 'unrecognized hold phase'
        with self._changed:
            assert not self._held.is_set() or self._hold_done.is_set(), 'prior hold is still active'
            self._phase = hold
            for event in (self._held, self._released, self._disconnected, self._hold_done):
                event.clear()

    def __enter__(self):
        super().__enter__()  # short, mode-0700 /tmp root; independent of inherited TMPDIR
        try:
            if self._autostart:
                self.start()
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def __exit__(self, exc_type, *rest):
        try:
            self.stop()
        finally:
            self.release()
            # Only teardown (not stop/cancel assertions) can clean residual
            # processes in a process group started by this fixture.
            for group in self._groups:
                try:
                    os.killpg(group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            super().__exit__(exc_type, *rest)

    def _setup(self, root):
        super()._setup(root)
        config = self.config.read_text(encoding='utf-8').replace('    api_key: fixture-only\n', '')
        self.config.write_text(config.replace('  ollama:\n', f'  ollama:\n    allowed_models: [{MODEL}]\n', 1),
                               encoding='utf-8')
        agent = self.bundle / 'agent.yaml'
        agent.write_text(agent.read_text(encoding='utf-8') + 'workspace: none\n', encoding='utf-8')
        self.server_cwd = root / 'server'
        self.server_cwd.mkdir(mode=0o700)
        self.env['TERM_LLM_JOBS_TOKEN'] = self.token

    def start(self):
        assert self.p is None or self.p.poll() is not None, 'jobs server is already running'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.port = sock.getsockname()[1]
        self.url = f'http://127.0.0.1:{self.port}'
        self.env['TERM_LLM_JOBS_SERVER'] = self.url
        self._serves += 1
        self.log = self.root / f'jobs-{self._serves}.log'
        args = [self.binary, 'serve', 'jobs', '--host', '127.0.0.1', '--port', str(self.port),
                '--auth', 'bearer', '--token', self.token, *self._extra]
        with self.log.open('wb') as log:
            self.p = subprocess.Popen(args, cwd=self.server_cwd, env=self.env,
                                      stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                      start_new_session=True)
        self._groups.append(self.p.pid)
        deadline = time.monotonic() + 8
        while self.p.poll() is None and time.monotonic() < deadline:
            try:
                status, _ = self.api('GET', '/v2/jobs')
                if status == 200:
                    return self
            except OSError:
                pass
            time.sleep(.03)
        raise AssertionError(('jobs server did not start', self.p.poll(),
                              self.log.read_text(errors='replace')[-1800:].replace(self.token, '[fixture bearer]')))

    def stop(self, kill=False):
        if self.p is not None and self.p.poll() is None:
            if kill:
                self.p.kill()
            else:
                self.p.terminate()
            try:
                self.p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait(timeout=3)
                raise AssertionError('jobs server did not stop on SIGTERM')

    def api(self, method, path, body=None, *, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['Authorization'] = 'Bearer ' + self.token
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            conn.request(method, path, None if body is None else json.dumps(body), headers)
            res = conn.getresponse()
            data = res.read()
            return res.status, json.loads(data) if data else None
        finally:
            conn.close()

    def cli(self, *args, input=None):
        return subprocess.run([self.binary, 'jobs', *map(str, args)], text=True,
                              cwd=self.server_cwd, env=self.env, capture_output=True, timeout=6,
                              input=input, stdin=subprocess.DEVNULL if input is None else None)

    def cli_json(self, *args):
        res = self.cli(*args)
        assert res.returncode == 0, (args[:2], res.stderr.strip().replace(self.token, '[fixture bearer]'))
        return json.loads(res.stdout)

    def job(self, name='named-reader', *, runner_config=None, **overrides):
        config = dict(agent_name=self.agent, instructions=READ_PROMPT, cwd=str(self.workspace),
                      provider='ollama', model=MODEL, tools='read_file', read_dir=[str(self.workspace)],
                      max_turns=4, persist_session=False)
        if runner_config is not None:
            config.update(runner_config)
        definition = dict(name=name, enabled=True, runner_type='llm', runner_config=config,
                          trigger_type='manual', trigger_config={}, timeout_seconds=20)
        definition.update(overrides)
        return definition

    def create(self, payload):
        return self.cli_json('create', '--data', json.dumps(payload))

    def trigger(self, name):
        return self.cli_json('trigger', name)

    def run_get(self, run_id):
        return self.cli_json('run', 'get', run_id)

    def run_events(self, run_id):
        return self.cli_json('run', 'events', run_id, '--json')

    def wait(self, run_id, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.assert_clean()
            run = self.run_get(run_id)
            if run['status'] not in ACTIVE:
                return run
            time.sleep(.05)
        raise AssertionError('run did not become terminal: ' + run_id)

    def wait_held(self, timeout=7):
        deadline = time.monotonic() + timeout
        while not self._held.is_set() and time.monotonic() < deadline:
            self.assert_clean()
            self._held.wait(.035)
        self.assert_clean()
        assert self._held.is_set(), 'provider did not reach the selected hold'

    def release(self):
        self._released.set()

    def wait_disconnected(self, timeout=5):
        assert self._disconnected.wait(timeout), 'held provider socket did not disconnect'
        assert self._hold_done.wait(1), 'held provider handler did not finish'
        self.assert_clean()

    def _hold(self, conn):
        deadline = time.monotonic() + 25
        while not self._released.is_set():
            assert time.monotonic() < deadline, 'fixture provider hold exceeded test bound'
            ready, _, _ = select.select([conn], [], [], .03)
            if ready and not conn.recv(1, socket.MSG_PEEK):
                self._disconnected.set()
                return False
        return True

    stream = staticmethod(_stream)

    def _handler(self):
        fixture = self

        class Handler(super()._handler()):
            def do_POST(self):
                held = sent = False
                try:
                    assert self.path == '/v1/chat/completions', 'unexpected provider POST route'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024, 'unexpected provider POST size'
                    body = json.loads(self.rfile.read(size))
                    with fixture._changed:
                        index = len(fixture._requests)
                        fixture._requests.append(body)
                        fixture._changed.notify_all()
                    assert body.get('model') == MODEL, 'unexpected provider model'
                    assert body.get('stream') is True, 'provider request must be streaming'
                    reply = fixture._reply(body, index)
                    parts = fixture.stream(reply, index)
                    phase = 'after_read' if isinstance(reply, str) else 'before_read'
                    with fixture._changed:
                        if fixture._phase == phase:
                            fixture._phase = None
                            held = True
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(sum(map(len, parts))))
                    self.end_headers()
                    sent = True
                    if held:
                        fixture._held.set()
                        if not fixture._hold(self.connection):
                            return
                    for part in parts:
                        self.wfile.write(part)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    if held and not fixture._released.is_set():
                        fixture._disconnected.set()
                except Exception as error:
                    fixture._record_error(f'{type(error).__name__}: {error}')
                    if not sent:
                        try:
                            self._send(500, b'{"error":{"message":"fixture rejected request"}}')
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                finally:
                    if held:
                        fixture._hold_done.set()

        return Handler

    def reply(self, body, index):
        messages = body['messages']
        wire = json.dumps(messages)
        assert self.deny_value not in wire, 'unselected bytes reached provider'
        assert last_user(body).strip() == READ_PROMPT, 'unexpected runner instructions'
        assert any(m.get('role') == 'system' and SYSTEM in text_content(m) for m in messages), (
            'installed profile instructions missing')
        names = {'read_file'}
        if self._go:
            # The pinned Go runner advertises these automatically. This peer
            # never invokes them; all candidate requests must be read_file only.
            names |= {'read_url', 'web_search'}
        assert tool_names(body) == names, 'incorrect jobs tool inventory'
        if not any(m.get('role') == 'tool' for m in messages):
            assert self.read_value not in wire, 'file evidence reached model before read'
            return tool_call(READ_ID, 'read_file', READ_ARGS)
        output = receipt(messages, READ_ID, 'read_file', READ_ARGS)
        evidence = re.findall(r'observation-[0-9a-f]{32}', output)
        assert evidence == [self.read_value], 'real scoped file evidence missing from provider follow-up'
        return f'Observed repository value: {evidence[0]}.'
