"""A loopback client proxy serving ChatGPT Responses and TypeSafe System One.

Synthetic credentials only. The configuration is the classify Guardian with an
LLM fallback and a proxy that names no provider list.
"""

import http.server
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from chat_driver import _visible
from chat_session_fixture import Terminal
from chatgpt_driver import DISCOVERY_PATH, PREFIX, sse_chunks

TOKEN = 'fake-classify-proxy-token'
MOUNT = '/fixture/judge'
REVIEW_MARK = '>>> APPROVAL REQUEST START'
COMMAND = 'printf x >> count.txt'
PROMPT = 'Append x to count.txt once using the shell'

ALLOW = json.dumps(dict(outcome='allow', risk_level='low', user_authorization='high',
                        rationale='The user asked for this fixture change.'))
DENY = json.dumps(dict(outcome='deny', risk_level='high', user_authorization='unknown',
                       rationale='Not authorized.'))


def answers(risk='low', authorization='explicit', outcome='allow', confidence=0.9):
    choice = lambda value: dict(type='choice', choice=value, confidence=confidence,
                                probabilities={value: confidence})
    return dict(model='jev-fixture', usage=dict(input_tokens=11, output_tokens=7),
                answers=dict(risk_level=choice(risk), user_authorization=choice(authorization),
                             outcome=choice(outcome)))


SAFE = answers()
UNSAFE = answers(risk='high')


def route(ident, family, profile, prefix, **extra):
    return dict(id=ident, family=family,
                routes=[dict(name=ident, profile=profile, local_prefix=prefix, **extra)])


class Proxy:
    """`judgements` are classifier replies: a dict, raw bytes, or an HTTP status.
    `reviews` are fallback replies: verdict text, or an HTTP status."""

    def __init__(self, judgements=(SAFE,), reviews=(), command=COMMAND, guardian=None,
                 config=None, classification=True, extra=''):
        self.judgements = list(judgements)
        self.reviews = list(reviews)
        self.command = command
        self.guardian = guardian
        self.config_text = config
        self.classification = classification
        self.extra = extra
        self.main, self.classified, self.reviewed, self.discoveries = [], [], [], []
        self.errors = []
        self.stalled, self.release = threading.Event(), threading.Event()
        self.binary = str(Path(sys.argv[1]).resolve())

    def discovery(self):
        providers = [route('chatgpt', 'inference', 'chatgpt', PREFIX, websocket=True)]
        if self.classification:
            providers.append(route('typesafe', 'classification', 'typesafe', MOUNT + '/'))
        return dict(revision=1, providers=providers)

    def __enter__(self):
        owner = self

        class Peer(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, chunks, kind='application/json'):
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(sum(map(len, chunks))))
                    self.end_headers()
                    for chunk in chunks:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (ConnectionError, TimeoutError):
                    pass

            def authorized(self):
                if self.headers.get_all('Authorization') == [f'Bearer {TOKEN}']:
                    return True
                owner.errors.append(f'bad authorization on {self.path}')
                self.reply(401, [b'{}'])
                return False

            def do_GET(self):
                if not self.authorized():
                    return
                if self.path != DISCOVERY_PATH:
                    owner.errors.append(f'unexpected GET {self.path}')
                    return self.reply(404, [b'{}'])
                owner.discoveries.append(self.headers.get('X-Term-LLM-Proxy-Capabilities', ''))
                self.reply(200, [json.dumps(owner.discovery()).encode()])

            def do_POST(self):
                if not self.authorized():
                    return
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == MOUNT + '/v1/systemone':
                    return self.classify(raw)
                if self.path != PREFIX + 'responses':
                    owner.errors.append(f'unexpected POST {self.path}')
                    return self.reply(404, [b'{}'])
                body = json.loads(raw)
                if REVIEW_MARK in raw.decode():
                    index = len(owner.reviewed)
                    owner.reviewed.append(body)
                    turn = owner.reviews[index] if index < len(owner.reviews) else 500
                    if isinstance(turn, int):
                        return self.reply(turn, [b'{}'])
                    return self.reply(200, sse_chunks(turn), 'text/event-stream')
                index = len(owner.main)
                owner.main.append(body)
                turn = 'FINISHED'
                if index == 0:
                    call = dict(type='function_call', id='fc_x', call_id='call_x', name='shell',
                                arguments=json.dumps(dict(command=owner.command)), status='completed')
                    turn = [dict(type='response.output_item.done', output_index=0, item=call),
                            dict(type='response.completed',
                                 response=dict(status='completed', output=[call]))]
                self.reply(200, sse_chunks(turn), 'text/event-stream')

            def classify(self, raw):
                index = len(owner.classified)
                owner.classified.append((dict(self.headers.items()), json.loads(raw)))
                if not owner.judgements:
                    return self.reply(500, [b'{}'])
                verdict = owner.judgements[min(index, len(owner.judgements) - 1)]
                if verdict == 'stall':
                    # Answers only after the client should have given up.
                    owner.stalled.set()
                    owner.release.wait(8)
                    verdict = SAFE
                if isinstance(verdict, int):
                    return self.reply(verdict, [b'{"error":"fixture-secret-echo"}'])
                self.reply(200, [verdict if isinstance(verdict, bytes) else json.dumps(verdict).encode()])

        self.tmp = tempfile.TemporaryDirectory(prefix='blood-classify-')
        self.root = Path(self.tmp.name)
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Peer)
        self.server.daemon_threads = True
        url = f'http://127.0.0.1:{self.server.server_port}'
        guardian = self.guardian
        if guardian is None:
            guardian = ('guardian:\n  backend: classify\n'
                        '  fallback: {provider: chatgpt, model: codex-auto-review-medium}\n')
        text = self.config_text
        if text is None:
            text = f'default_provider: chatgpt\n{guardian}proxy:\n  url: {url}\n  token: {TOKEN}\n'
        self.config = self.root / 'config.yaml'
        self.config.write_text(text.replace('@URL@', url) + self.extra, encoding='utf-8')
        self.config.chmod(0o600)
        self.env = dict(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / '.config'),
                        TERM_LLM_CONFIG=str(self.config), TERM='xterm-256color',
                        LC_ALL='C.UTF-8', PATH='/usr/bin:/bin', SHELL='/bin/sh',
                        TERM_LLM_SKIP_UPDATE_CHECK='1')
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, kind, *_):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()
        if kind is None and self.errors:
            raise AssertionError('; '.join(self.errors))

    def ran(self):
        """How many times the reviewed command executed."""
        path = self.root / 'count.txt'
        return len(path.read_bytes()) if path.exists() else 0

    def log(self):
        path = self.root / '.local/share/term-llm/guardian/escalations.jsonl'
        if not path.exists():
            return []
        assert path.stat().st_mode & 0o777 == 0o600, path.stat()
        assert path.parent.stat().st_mode & 0o777 == 0o700, path.parent.stat()
        return [json.loads(line) for line in path.read_text().splitlines()]

    def outputs(self):
        """Tool results returned to the model."""
        return [item['output'] for body in self.main[1:] for item in body['input']
                if item.get('type') == 'function_call_output']

    def ask(self, *flags, approval=('--approval', 'auto')):
        return subprocess.run(
            [self.binary, 'ask', '--no-session', '--no-search', '--tools', 'shell', *approval, *flags,
             '--text', '--no-spinner', PROMPT],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=30)

    def chat(self, approval=('--approval', 'auto'), answer=None, cancel=False, before=b''):
        """One prompt in a real terminal. `answer` replies to a manual prompt;
        `cancel` presses Esc once the classifier has stalled."""
        terminal = Terminal(self.binary, [self.binary, 'chat', '--no-session', '--tools', 'shell',
                                          *approval], self.env, self.root, 30, 140)
        raw = []
        feed = terminal.frame.feed

        def record(data):
            raw.append(data)
            feed(data)

        terminal.frame.feed = record
        try:
            terminal.expect('Type a message', timeout=15)
            self.idle = self.ready = terminal.screen()
            if before:
                terminal.send(before)
                self.ready = terminal.expect_idle()
            terminal.send(PROMPT.encode() + b'\r')
            if answer is not None:
                terminal.expect('y/n', timeout=15)
                terminal.send(answer.encode())
            if cancel:
                terminal.expect('Guardian · shell', timeout=15)
                assert self.stalled.wait(5), terminal.screen()
                terminal.send(b'\x1b')
            else:
                terminal.expect('FINISHED', timeout=20)
            terminal.expect_idle()
            terminal.send(b'/quit\r')
            terminal.finish()
            return _visible(''.join(raw).encode())
        finally:
            terminal.close()
