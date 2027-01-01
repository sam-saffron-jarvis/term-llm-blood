#!/usr/bin/env python3
"""Check Blood loop's direct Ollama admission and tool-free request envelope."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread


CANARY = 'synthetic-private-setting'
ASK_MODEL = 'ask-model'
CLI_MODEL = 'cli-model'
DENIED_MODEL = CANARY + '-denied-model'
SYSTEM = 'ask instructions'
PROMPT = 'route prompt'
REPLY = 'fixture reply'
HEADER = 'X-Synthetic-Setting'


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 4

    def do_POST(self):
        size = int(self.headers['Content-Length'])
        assert 0 < size <= 32 * 1024, size
        raw = self.rfile.read(size)
        self.server.posts.append((self.path, dict(self.headers.items()), raw))
        if self.path != '/v1/chat/completions':
            self.send_error(404)
            return
        chunks = [
            {'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': REPLY},
                          'finish_reason': None}]},
            {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
        ]
        body = ''.join(f'data: {json.dumps(chunk)}\n\n' for chunk in chunks)
        payload = (body + 'data: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


def settings(origin, *, ask_model=ASK_MODEL, entry_extra='', root_extra='', suffix='', instructions=SYSTEM):
    line = '' if instructions is None else f'  instructions: {json.dumps(instructions)}\n'
    return (
        'default_provider: ollama:global-model\n'
        f'ask:\n  provider: ollama\n  model: {ask_model}\n{line}'
        'tools:\n  enabled: []\n'
        'providers:\n  ollama:\n    model: provider-model\n'
        f'    allowed_models: [{ASK_MODEL}, {CLI_MODEL}]\n'
        f'    base_url: {json.dumps(origin + suffix)}\n'
        + entry_extra + root_extra
    )


def rejected_configs(origin):
    proxy = json.dumps({'url': origin + '/' + CANARY, 'token': CANARY})
    yield 'global proxy', settings(origin, root_extra=f'proxy: {proxy}\n')
    yield 'selected proxy', settings(origin, entry_extra=f'    proxy: {proxy}\n')
    yield 'selected headers', settings(
        origin, entry_extra=f'    headers: {json.dumps({HEADER: CANARY})}\n',
    )
    yield 'selected api_key', settings(origin, entry_extra=f'    api_key: {CANARY}\n')
    yield 'selected url', settings(
        origin, entry_extra=f'    url: {json.dumps(origin + "/" + CANARY)}\n',
    )
    yield 'configured API path', settings(origin, suffix='/v1')
    yield 'empty headers', settings(origin, entry_extra='    headers: {}\n')
    yield 'null api_key', settings(origin, entry_extra='    API_KEY: null\n')
    yield 'null url', settings(origin, entry_extra='    url: ~\n')
    yield 'null type', settings(origin, entry_extra='    type: null\n')
    yield 'null proxy', settings(origin, root_extra='proxy: null\n')
    yield 'disabled Ollama', settings(origin, entry_extra='    enabled: false\n')
    yield 'disallowed ask model', settings(origin, ask_model=DENIED_MODEL)


def assert_no_connection(server, label):
    # Before the serving thread starts, even a short-lived TCP connection
    # remains in the socket backlog. Reject any dial, not just parsed HTTP.
    server.socket.setblocking(False)
    try:
        try:
            peer, _ = server.socket.accept()
        except BlockingIOError:
            return
        with peer:
            raise AssertionError((label, 'rejected route dialed the fixture'))
    finally:
        server.socket.setblocking(True)


def main(binary, root):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)

    def run(*extra):
        return subprocess.run(
            [str(binary), 'loop', '--no-session', '--no-search', '--max', '1',
             '--done-file', 'done.txt:COMPLETE', '--max-output-tokens', '37', *extra, PROMPT],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
        )

    with ThreadingHTTPServer(('127.0.0.1', 0), OllamaFixture) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        forbidden = tuple(s.lower().encode() for s in (CANARY, HEADER, origin, SYSTEM))
        for label, text in rejected_configs(origin):
            config.write_text(text, encoding='utf-8')
            try:
                result = run()
            finally:
                assert_no_connection(server, label)
            assert result.returncode > 0 and not result.stdout and result.stderr.strip(), (
                label, 'expected an explicit rejection', result.returncode,
            )
            assert not any(value in result.stderr.lower() for value in forbidden), (
                label, 'raw setting in rejection diagnostic',
            )

        config.write_text(settings(origin, suffix='/'), encoding='utf-8')
        server.posts = []
        serving = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        serving.start()
        try:
            for instructions, flags, model, system in (
                (SYSTEM, (), ASK_MODEL, SYSTEM),
                (SYSTEM, ('-p', f'ollama:{CLI_MODEL}', '-m', 'override'), CLI_MODEL, 'override'),
                (SYSTEM, ('--system-message=',), ASK_MODEL, ''),
                (None, (), ASK_MODEL, 'You are a helpful assistant.'),
                ('', (), ASK_MODEL, ''),
            ):
                config.write_text(settings(origin, suffix='/', instructions=instructions), encoding='utf-8')
                server.posts.clear()
                result = run(*flags)
                assert result.returncode == 0 and result.stdout == (REPLY + '\n').encode(), (
                    'expected one completed reply', result.returncode, result.stderr,
                )
                assert b'Max iterations (1) reached' in result.stderr, result.stderr
                assert len(server.posts) == 1, ('expected one request', len(server.posts))
                path, headers, raw = server.posts[0]
                assert path == '/v1/chat/completions', path
                assert not any(name.lower() in ('authorization', 'proxy-authorization')
                               for name in headers), 'unexpected credential header'
                assert CANARY.encode() not in raw, 'unexpected private setting on wire'
                wire = json.loads(raw)
                assert wire['model'] == model, wire
                assert wire['stream'] is True and wire['max_tokens'] == 37, wire
                assert not wire.get('tools'), wire
                expected = [{'role': 'user', 'content': PROMPT}]
                if system:
                    expected.insert(0, {'role': 'system', 'content': system})
                assert wire['messages'] == expected, wire
        finally:
            server.shutdown()
            serving.join()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='route-') as temp:
        main(binary, Path(temp))
    print('OK: loop rejects unsupported route settings before dialing and sends a direct request')
