#!/usr/bin/env python3
"""Exercise Blood's named embedding route policy using only ephemeral loopback ports."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading


CANARY = 'private-a46-policy-marker'
FIRST_TOKEN = CANARY + '-first-token'
SECOND_TOKEN = CANARY + '-second-token'
TEXT = 'synthetic embedding input'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers.get('Content-Length', 0))
        if not 0 < size <= 4096:
            self.send_error(400)
            return
        request = json.loads(self.rfile.read(size))
        self.server.requests.append((self.path, self.headers.get_all('Authorization', []), request))
        reply = json.dumps({
            'model': request['model'], 'data': [{'index': 0, 'embedding': [1, 0]}],
        }).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


class Fixture(HTTPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), Handler)
        self.requests = []

    def get_request(self):
        peer, address = super().get_request()
        peer.settimeout(2)
        return peer, address


def snapshot(origin, *, name='second', selector='first:first-override', overrides=None, extra=''):
    second = dict(type='openai_compatible', model='second-model',
                  base_url=origin + '/second/v1///', api_key=SECOND_TOKEN)
    second.update(overrides or {})
    # The chat provider deliberately shares the embedding name. It must not
    # supply the endpoint, model, or credential for a named embedding route.
    return ('default_provider: second\nproviders:\n  second:\n'
            '    type: openai_compatible\n    model: chat-model\n'
            f'    base_url: "{origin}/chat/v1"\n    api_key: "{CANARY}-chat-token"\n'
            f'embed:\n  provider: {json.dumps(selector)}\n'
            f'  openai: {{base_url: "{origin}/builtin/v1", api_key: "{CANARY}-builtin-token"}}\n'
            f'  providers:\n    first:\n      model: first-model\n'
            f'      base_url: "{origin}/first/v1"\n      api_key: "{FIRST_TOKEN}"\n'
            f'    {name}:\n'
            + ''.join(f'      {key}: {json.dumps(value)}\n'
                      for key, value in second.items() if value is not None)
            + extra)


def run(binary, root, config, env, settings, selector=None, *flags):
    config.write_text(settings, encoding='utf-8')
    args = ['--provider', selector] if selector is not None else []
    return subprocess.run(
        [str(binary), '--config', str(config), 'embed', *args, *flags, TEXT], cwd=root, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=8,
    )


def check_positive(binary, root, config, env):
    with Fixture() as fixture:
        origin = f'http://127.0.0.1:{fixture.server_port}'
        thread = threading.Thread(target=fixture.serve_forever, daemon=True)
        thread.start()
        try:
            for selector, overrides, path, token, model in (
                (None, None, '/first/v1/embeddings', FIRST_TOKEN, 'first-override'),
                ('second', None, '/second/v1/embeddings', SECOND_TOKEN, 'second-model'),
                ('second', {'api_key': None}, '/second/v1/embeddings', None, 'second-model'),
            ):
                start = len(fixture.requests)
                result = run(binary, root, config, env, snapshot(origin, overrides=overrides), selector)
                assert result.returncode == 0, ('fixture control failed', selector, result.returncode)
                output = json.loads(result.stdout)
                assert output['model'] == model and output['dimensions'] == 2, 'wrong route result'
                assert fixture.requests[start:] == [(
                    path, [] if token is None else [f'Bearer {token}'],
                    {'model': model, 'input': [TEXT], 'encoding_format': 'float'},
                )], ('wrong embedding request', selector, model)

            # A bare base does not get an implicit /v1. The winning inline model
            # may itself contain a colon, and the retrieval hint changes only input.
            model = 'Qwen3-Embedding:fixture'
            result = run(binary, root, config, env, snapshot(origin, overrides={'base_url': origin}),
                         'second:' + model, '--task-type', 'RETRIEVAL_QUERY')
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout)['embeddings'][0]['text'] == TEXT
            assert fixture.requests[-1] == (
                '/embeddings', [f'Bearer {SECOND_TOKEN}'],
                {'model': model, 'encoding_format': 'float', 'input': [
                    'Instruct: Given a user question, retrieve relevant passages that answer it\nQuery: ' + TEXT,
                ]},
            )
        finally:
            fixture.shutdown()
            thread.join(timeout=3)
        assert len(fixture.requests) == 4, 'unexpected extra requests'


def rejected_cases(origin, credential):
    for label, extra in (
        ('configured proxy', f'proxy: {{url: "{origin}/{CANARY}", token: "{CANARY}", providers: [first]}}\n'),
        ('empty proxy policy', 'proxy: {}\n'),
        ('mixed-case null proxy policy', 'PrOxY: null\n'),
        ('alias in an unselected setting', 'unused: [&anchor x, *anchor]\n'),
    ):
        yield label, snapshot(origin, extra=extra), 'second'
    yield 'scoped proxy policy', snapshot(origin).replace(
        '    model: chat-model\n', '    model: chat-model\n    PrOxY: {}\n',
    ), 'second'
    yield 'non-ASCII header key spelling', snapshot(origin).replace(
        '      model: "second-model"\n', '      model: "second-model"\n      headerſ: {X-Fixture: synthetic}\n',
    ), 'second'
    yield 'reserved name', snapshot(origin, name='openai'), 'openai:override'
    yield 'unknown override', snapshot(origin), 'absent:override'
    yield 'unknown default', snapshot(origin, selector='absent'), None
    for field, value in (
        ('headers', {'X-Fixture': CANARY}), ('type', 'ollama'), ('model', None), ('base_url', None),
    ):
        yield field, snapshot(origin, overrides={field: value}), 'second'
    for label, reference in (
        ('environment reference', '${A46_SYNTHETIC_TOKEN}'),
        ('unbraced environment reference', '$A46_SYNTHETIC_TOKEN'),
        ('file reference', credential.as_uri()),
        ('vault reference', f'op://{CANARY}/entry/token'),
        ('command reference', f'$({CANARY}-missing-command)'),
    ):
        yield label, snapshot(origin, overrides={'api_key': reference}), 'second'
    authority = origin.removeprefix('http://')
    for label, url in (
        ('userinfo', f'http://{CANARY}@{authority}/v1'),
        ('query', f'{origin}/v1?key={CANARY}'),
        ('fragment', f'{origin}/v1#{CANARY}'),
        ('backslash', f'{origin}/v1\\{CANARY}'),
        ('control byte', f'{origin}/v1/\t{CANARY}'),
        ('dot segment', f'{origin}/v1/./{CANARY}'),
        ('parent segment', f'{origin}/v1/../{CANARY}'),
        ('encoded dot segment', f'{origin}/v1/%2e%2E/{CANARY}'),
        ('encoded separator', f'{origin}/v1/%2f{CANARY}'),
        ('noncanonical IPv4', origin.replace('127.0.0.1', '127.1') + '/' + CANARY),
        ('unsupported scheme', f'https://{authority}/{CANARY}'),
    ):
        yield label, snapshot(origin, overrides={'base_url': url}), 'second'


def check_rejected(binary, root, config, env, credential):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.setblocking(False)
        origin = f'http://127.0.0.1:{listener.getsockname()[1]}'
        for label, settings, selector in rejected_cases(origin, credential):
            try:
                result = run(binary, root, config, env, settings, selector)
            finally:
                # A completed handshake remains accept-ready after the client
                # exits; this catches connects even without any HTTP request.
                try:
                    peer, _ = listener.accept()
                except BlockingIOError:
                    pass
                else:
                    peer.close()
                    raise AssertionError((label, 'forbidden TCP connection'))
            assert result.returncode > 0 and not result.stdout and result.stderr.strip(), (
                label, 'expected denial', result.returncode,
            )
            assert not any(value.encode() in result.stderr for value in (CANARY, origin, TEXT)), (
                label, 'unredacted diagnostic',
            )


def main(binary, root):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1',
               A46_SYNTHETIC_TOKEN=CANARY)
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    env['TERM_LLM_CONFIG'] = str(config)
    credential = root / f'{CANARY}.txt'
    credential.touch(mode=0o600)
    credential.write_text(CANARY, encoding='utf-8')
    check_positive(binary, root, config, env)
    check_rejected(binary, root, config, env, credential)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(f'usage: {sys.argv[0]} path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a46-policy-') as temp:
        main(binary, Path(temp))
    print('OK: explicit named embedding routes work; rejected configs never connect')
