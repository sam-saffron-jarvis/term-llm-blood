"""Disposable installed profile and a real streaming Chat Completions loopback peer.

All process settings come from a private disposable home. Tests start the
requested executable directly, with no credentials, wrappers or remote model.
"""

from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace


AGENT = PROFILE = 'fixture-b6a'
MODEL = 'b6a-tiny'
SYSTEM = 'Synthetic B6a repository observer instructions.'
READ_FILE = 'observation.txt'
DENY_FILE = 'denied.txt'
READ_PROMPT = f'Inspect this repository by reading {READ_FILE} and report its value.'
DENY_PROMPT = f'Inspect this repository by reading {DENY_FILE} and report its value.'
CONTINUE_PROMPT = 'Continue this session and repeat the earlier observed value without another tool.'
PLAIN_PROMPT = 'Reply with the plain baseline marker.'
PLAIN_REPLY = 'B6a plain baseline marker.'
DENY_REPLY = 'The file read was denied.'
READ_ID = 'call_b6a_read'
DENY_ID = 'call_b6a_deny'


def tool_call(call_id, name, arguments):
    """Reply spec for a single streamed Chat Completions function call."""
    return (call_id, name, arguments)


def text_content(message):
    value = message.get('content')
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ''.join(part.get('text', '') for part in value
                       if isinstance(part, dict) and part.get('type') == 'text')
    return ''


def last_user(body):
    return next(text_content(message) for message in reversed(body['messages'])
                if message.get('role') == 'user')


def tool_names(body):
    return {spec['function']['name'] for spec in (body.get('tools') or [])}


def receipt(messages, call_id, name, args):
    """Require an adjacent, exactly paired function call and actual tool output."""
    outputs = [i for i, m in enumerate(messages) if m.get('tool_call_id') == call_id]
    assert len(outputs) == 1, ('expected one tool receipt', call_id, len(outputs))
    i = outputs[0]
    result = messages[i]
    assert i > 0 and result['role'] == 'tool', ('unpaired tool receipt', call_id)
    call = messages[i - 1]
    assert call['role'] == 'assistant', ('expected adjacent assistant tool call', call_id)
    [matched] = [c for c in call['tool_calls'] if c['id'] == call_id]
    assert matched.get('type') == 'function' and matched['function']['name'] == name
    assert json.loads(matched['function']['arguments']) == args
    return text_content(result)


def _sse(reply, index):
    def event(delta, finish=None):
        return ('data: ' + json.dumps(dict(id=f'chatcmpl-b6a-{index}',
                object='chat.completion.chunk', created=1700000000, model=MODEL,
                choices=[dict(index=0, delta=delta, finish_reason=finish)])) + '\n\n').encode()

    if isinstance(reply, str):
        mid = max(1, len(reply) // 2)
        yield event(dict(role='assistant', content=reply[:mid]))
        yield event(dict(content=reply[mid:]))
        yield event({}, 'stop')
    else:
        call_id, name, args = reply
        args = json.dumps(args, separators=(',', ':'))
        mid = max(1, len(args) // 2)
        yield event(dict(role='assistant', tool_calls=[dict(index=0, id=call_id,
                    type='function', function=dict(name=name, arguments=args[:mid]))]))
        yield event(dict(tool_calls=[dict(index=0, function=dict(arguments=args[mid:]))]))
        yield event({}, 'tool_calls')
    yield b'data: [DONE]\n\n'


class Fixture:
    """`reply(body, index)` may override `fx.reply(body, index)` for extra scenarios.

    Return text or `tool_call(...)`. Default prompts assert the exact exposed
    tool set, installed instructions, paired receipt, absence of denied bytes,
    and retention of the earlier answer during continuation.
    """

    def __init__(self, reply=None, *, enabled=('read_file',), config_extra=''):
        self._reply = reply if reply is not None else self.reply
        self._enabled = tuple(enabled)
        self._config_extra = config_extra
        self._changed = threading.Condition()
        self._requests = []
        self._errors = []
        self._serves = 0
        self._go = False

    def __enter__(self):
        # Chromium's SingletonSocket must fit the Unix socket path limit,
        # even when the source directory or inherited TMPDIR is deeply nested.
        self._temp = tempfile.TemporaryDirectory(prefix='b6a-', dir='/tmp')
        try:
            self._setup(Path(self._temp.name))
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, *rest):
        try:
            if hasattr(self, '_thread'):
                self._provider.shutdown()
                self._thread.join(timeout=3)
            if hasattr(self, '_provider'):
                self._provider.server_close()
            if exc_type is None:
                self.assert_clean()
        finally:
            self._temp.cleanup()

    def _setup(self, root):
        self.root = root
        self.home = root / 'home'
        self.workspace = self.cwd = root / 'repo'
        self.agent = AGENT
        self.token = 'b6a-loopback-' + secrets.token_hex(16)
        self.read_path = self.workspace / READ_FILE
        self.deny_path = self.workspace / DENY_FILE
        self.read_value = 'observation-' + secrets.token_hex(16)
        self.deny_value = 'unread-' + secrets.token_hex(16)
        self.read_answer = f'Observed repository value: {self.read_value}.'
        self.continue_answer = f'Earlier repository value: {self.read_value}.'
        self.workspace.mkdir()
        # Materialize the standard empty repository layout only inside the
        # fixture; no `git init`, config writes to existing repos, or commits.
        git = self.workspace / '.git'
        (git / 'objects').mkdir(parents=True)
        (git / 'refs' / 'heads').mkdir(parents=True)
        (git / 'HEAD').write_text('ref: refs/heads/main\n', encoding='utf-8')
        (self.workspace / 'README.md').write_text('# Synthetic B6a repository\n', encoding='utf-8')
        self.read_path.write_text(self.read_value + '\n', encoding='utf-8')
        self.deny_path.write_text(self.deny_value + '\n', encoding='utf-8')

        self._provider = ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.provider_url = f'http://127.0.0.1:{self._provider.server_port}'
        xdg = {key: self.home / value for key, value in {'CONFIG_HOME': '.config',
               'DATA_HOME': '.local/share', 'STATE_HOME': '.local/state',
               'CACHE_HOME': '.cache', 'RUNTIME_DIR': 'run'}.items()}
        for path in [*xdg.values(), root / 'tmp']:
            path.mkdir(mode=0o700, parents=True)
        self.config = xdg['CONFIG_HOME'] / 'term-llm' / 'config.yaml'
        self.bundle = self.config.parent / 'agents' / self.agent
        self.bundle.mkdir(mode=0o700, parents=True)
        self.config.write_text(f'''\
default_provider: ollama
provider_discovery: config
providers:
  ollama:
    type: openai_compatible
    model: {MODEL}
    base_url: {self.provider_url}/v1
    api_key: fixture-only
serve:
  auto_title: false
skills:
  enabled: false
{self._config_extra}''', encoding='utf-8')
        (self.bundle / 'agent.yaml').write_text(f'''\
name: {self.agent}
description: Synthetic installed B6a repository observer
provider: ollama
model: {MODEL}
max_turns: 4
tools: {{enabled: {json.dumps(self._enabled)}}}
''', encoding='utf-8')
        (self.bundle / 'system.md').write_text(SYSTEM + '\n', encoding='utf-8')
        self.env = {f'XDG_{key}': str(path) for key, path in xdg.items()}
        self.env.update(HOME=str(self.home), TMPDIR=str(root / 'tmp'),
                        TERM_LLM_CONFIG=str(self.config), TERM_LLM_SKIP_UPDATE_CHECK='1',
                        TERM_LLM_OFFLINE='1', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                        PATH='/usr/bin:/bin', TERM='dumb', LC_ALL='C.UTF-8', TZ='UTC',
                        NO_PROXY='127.0.0.1,localhost,::1', no_proxy='127.0.0.1,localhost,::1')
        # Keep inadvertent outbound HTTP inside this loopback fixture; no inherited proxies.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.provider_url
        thread = threading.Thread(target=self._provider.serve_forever, args=(0.025,), daemon=True)
        thread.start()
        self._thread = thread

    def _handler(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def _send(self, code, data, kind='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == '/v1/models':
                    self._send(200, json.dumps({'object': 'list', 'data': [{'id': MODEL,
                               'object': 'model', 'created': 1700000000, 'owned_by': 'fixture'}]}).encode())
                else:
                    self._send(404, b'{"error":"not a fixture endpoint"}')

            def do_CONNECT(self):
                fixture._record_error('unexpected proxy CONNECT')
                self._send(403, b'{"error":"loopback fixture only"}')

            def do_POST(self):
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
                    parts = tuple(_sse(fixture._reply(body, index), index))
                except Exception as error:
                    fixture._record_error(f'{type(error).__name__}: {error}')
                    self._send(500, b'{"error":{"message":"fixture rejected request"}}')
                    return
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(sum(map(len, parts))))
                    self.end_headers()
                    for part in parts:
                        self.wfile.write(part)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    # Explicit cancellation/teardown may close an active upstream socket.
                    pass

        return Handler

    def _record_error(self, error):
        with self._changed:
            self._errors.append(error)
            self._changed.notify_all()

    @property
    def requests(self):
        with self._changed:
            return self._requests[:]

    @property
    def posts(self):
        return len(self.requests)

    def assert_clean(self):
        with self._changed:
            assert not self._errors, ('loopback provider contract', tuple(self._errors))

    def wait_posts(self, count, timeout=5):
        with self._changed:
            reached = self._changed.wait_for(lambda: len(self._requests) >= count or self._errors,
                                             timeout=timeout)
        self.assert_clean()
        assert reached, ('provider POST count', count, self.posts)
        return self.requests

    def reply(self, body, index):
        messages = body['messages']
        prompt = last_user(body)
        wire = json.dumps(messages)
        installed = any(m.get('role') == 'system' and SYSTEM in text_content(m) for m in messages)
        assert self.deny_value not in wire, 'denied file bytes reached the provider'
        if prompt == PLAIN_PROMPT:
            assert not tool_names(body) and not installed, 'plain turn acquired profile privileges'
            return PLAIN_REPLY
        assert installed, 'installed profile instructions missing'
        expected = set(self._enabled)
        if self._go:
            # The pinned Go web runner advertises these additional tools even
            # with --no-search; the synthetic provider never calls them.
            expected |= {'manage_workspace', 'read_url', 'web_search'}
        assert tool_names(body) == expected, ('configured tool set not preserved', tool_names(body))
        if prompt in (READ_PROMPT, DENY_PROMPT):
            call_id, filename = (READ_ID, READ_FILE) if prompt == READ_PROMPT else (DENY_ID, DENY_FILE)
            args = dict(path=filename)
            if not any(m.get('tool_call_id') == call_id for m in messages):
                if prompt == READ_PROMPT:
                    assert self.read_value not in wire, 'fresh file bytes arrived before its read'
                return tool_call(call_id, 'read_file', args)
            output = receipt(messages, call_id, 'read_file', args)
            if prompt == DENY_PROMPT:
                assert re.search(r'denied|reject|declin|refus|not approved', output, re.I), 'expected denied tool receipt'
                return DENY_REPLY
            match = re.search(r'observation-[0-9a-f]{32}', output)
            assert match and match[0] == self.read_value, 'actual read not present in paired receipt'
            return f'Observed repository value: {match[0]}.'
        if prompt == CONTINUE_PROMPT:
            assert any(m['role'] == 'user' and READ_PROMPT in text_content(m) for m in messages), (
                'previous user prompt missing on continuation')
            prior = next((text_content(m) for m in messages if m['role'] == 'assistant'
                          and self.read_answer in text_content(m)), '')
            assert self.read_value in prior, 'previous assistant answer missing on continuation'
            return f'Earlier repository value: {re.search(r"observation-[0-9a-f]{32}", prior)[0]}.'
        raise AssertionError(('unexpected provider prompt', prompt, index))

    def argv(self, executable, *, port=8080, go=False, profile=True, auth=True, base='/chat', extra=()):
        executable = Path(executable)
        assert executable.is_absolute() and executable.is_file(), 'use the absolute path to an executable'
        args = [str(executable), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
                '--base-path', base, '--no-search']
        args.extend(('--auth', 'bearer', '--token', self.token) if auth else ('--no-auth',))
        if profile:
            args.extend(('--agent', self.agent, '--approval', 'prompt'))
            args.extend(('--default-agent', self.agent, '--no-projects') if go else
                        ('--read-dir', str(self.workspace)))
        if go:
            args.extend(('--disable-extensions', '--disable-widgets'))
        return args + list(map(str, extra))

    @contextmanager
    def serve(self, executable, *, go=False, profile=True, auth=True, base='/chat', extra=()):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        self._serves += 1
        self._go = go
        log_path = self.root / f'serve-{self._serves}.log'
        args = self.argv(executable, port=port, go=go, profile=profile, auth=auth, base=base, extra=extra)
        with log_path.open('wb') as log:
            process = subprocess.Popen(args, cwd=self.workspace, env=self.env,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                            break
                    except OSError:
                        time.sleep(0.025)
                else:
                    raise AssertionError('local serve listener did not start')
                assert process.poll() is None, (
                    'local serve startup failed', process.returncode,
                    log_path.read_text(errors='replace')[-1800:].replace(self.token, '[fixture bearer]'))
                origin = f'http://127.0.0.1:{port}'
                yield SimpleNamespace(port=port, origin=origin, base=base, url=origin + base,
                                      process=process, log=log_path, token=self.token,
                                      connect=lambda timeout=6: http.client.HTTPConnection('127.0.0.1', port, timeout=timeout))
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
