#!/usr/bin/env python3
"""Scoped protocol executable comparison: python3 -B tests/parity/scoped_parity.py ABS_BINARY go|previous|current.

All modes use the same scoped Go configuration and synthetic streamed turns.
Only the executable is copied into its private bin directory; no SDK can be
found. This is an offline comparison of plain unpinned model IDs, not a
certification of any live service, effort mapping, or arbitrary proxy modes.
"""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import quote

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, gem, msg, resp
from test_model_switch_guardian import Chat
from recovery_fixture import watch_effect


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/oc'  # Mount advertised by OC's real v2 HTTP reply.
PROMPT = 'Synthetic scoped protocol comparison.'
REPLY = 'Scoped protocol proof complete.'
MARKER = 'synthetic-configured-header'
SDK_ERROR = {'event': 'error', 'message': 'could not launch the provider SDK adapter'}
CASES = (
    ('chat', 'future-fixture-44', '/chat/completions', answer),
    ('responses', 'catalog-responses-44', '/responses', resp),
    ('messages', 'catalog-messages-44', '/messages/v1/messages', msg),
    ('gemini', 'catalog-gemini-44', '/gemini/models/catalog-gemini-44:streamGenerateContent?alt=sse', gem),
    # The exact same new selector must work on each protocol. Only unrelated
    # metadata differs. A rule matching the ID cannot pass these controls.
    ('chat', 'Zircon-91/Lab:rev', '/chat/completions', answer),
    ('responses', 'Zircon-91/Lab:rev', '/responses', resp),
    ('messages', 'Zircon-91/Lab:rev', '/messages/v1/messages', msg),
    ('gemini', 'Zircon-91/Lab:rev', '/gemini/models/Zircon-91%2FLab:rev:streamGenerateContent?alt=sse', gem),
)


@contextmanager
def public_origin(metadata):
    """Separate, numeric loopback public origin. Never redirect or forward."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def handle_request(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(length) if 0 < length <= 65536 else b''
            requests.append((self.command, self.path, self.headers, body))
            match = self.command == 'GET' and self.path == '/mirror/api.json'
            payload = json.dumps(metadata).encode() if match else b'{}'
            self.send_response(200 if match else 404)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_CONNECT = handle_request

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/mirror', requests
        finally:
            server.shutdown()
            thread.join(timeout=2)
            assert not thread.is_alive(), 'public fixture did not stop'


def configure(f, model, protocol, mirror, metadata):
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=mirror,
                 NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
    # Different direct and public destinations deliberately cannot serve the
    # inference request. /models alone grants the tested ID, with no family info.
    f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {model}
    base_url: "{f.url}/blocked-direct"
    allowed_models: [{model}]
    headers: {{X-Fixture: {MARKER}}}
proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
''', encoding='utf-8')
    f.config.chmod(0o600)
    f.catalog = {'data': [{'id': model}]}
    # Contradictory hints exercise Go's endpoint > model npm > provider npm
    # precedence. Even a full endpoint URL is only a family hint, never a URL
    # to contact. All such URLs are on the disposable mirror if misinterpreted.
    hints = {
        'chat': {'endpoint': mirror + '/blocked-chat', 'npm': '@ai-sdk/openai'},
        'responses': {'endpoint': mirror + '/responses', 'npm': '@ai-sdk/anthropic'},
        'messages': {},
        'gemini': {'npm': '@ai-sdk/google'},
    }
    metadata['opencode-go'] = {
        'api': mirror + '/blocked-api',
        'npm': '@ai-sdk/anthropic',
        'models': {model: {'id': model, 'provider': hints[protocol], 'limit': {'output': 4096}}},
    }


def check_public(requests, token):
    assert [(method, path) for method, path, _, _ in requests] == [
        ('GET', '/mirror/api.json')], 'wrong request(s) to public mirror'
    _, _, headers, payload = requests[0]
    assert not payload and not headers.get('Transfer-Encoding'), 'public GET has a body'
    for name in headers.keys():
        low = name.lower()
        assert not (low.startswith(('x-opencode-', 'x-term-llm-')) or low in {
            'authorization', 'proxy-authorization', 'x-api-key', 'x-goog-api-key',
            'api-key', 'cookie', 'session_id', 'session-id', 'x-session-id', 'x-fixture',
        }), f'attribution or secret header on public mirror: {low}'
    assert 'term-llm' not in headers.get('User-Agent', '').lower(), 'client attribution to public mirror'
    for sentinel in (token, MARKER, PROMPT):
        assert sentinel not in str(headers), 'private request data on public mirror'


def check_scoped(f, protocol, model, suffix):
    trace = [(req['method'], req['path']) for req in f.requests]
    assert trace == [('GET', DISCOVERY), ('GET', MOUNT + '/models'), ('POST', MOUNT + suffix)], trace
    discovery, models, post = f.requests
    assert discovery['body'] is None and models['body'] is None
    for request in (discovery, models):
        assert request['headers'].get('authorization') == 'Bearer ' + f.token, 'missing scoped auth'
    for request in (models, post):
        headers = request['headers']
        assert headers.get('x-opencode-client') == 'term-llm' and headers.get('x-opencode-session', '').strip()
    headers, body = post['headers'], post['body']
    assert isinstance(body, dict) and headers.get('content-type', '').split(';')[0] == 'application/json'
    if protocol == 'messages':
        assert headers.get('x-api-key') == f.token and headers.get('anthropic-version')
    else:
        assert headers.get('authorization') == 'Bearer ' + f.token
    if protocol == 'gemini':
        assert headers.get('x-goog-api-key') == f.token and 'model' not in body
        assert '/models/' + quote(model, safe=':') + ':' in post['path']
        user, = [turn for turn in body['contents'] if turn.get('role') == 'user']
        assert user['parts'] == [{'text': PROMPT}]
    else:
        assert body.get('model') == model and body.get('stream') is True
        field = 'input' if protocol == 'responses' else 'messages'
        user, = [turn for turn in body[field] if turn.get('role') == 'user']
        content = user['content']
        if isinstance(content, list):
            assert all(part.get('type') in ('text', 'input_text') for part in content)
            content = ''.join(part['text'] for part in content)
        assert content == PROMPT
    if protocol == 'responses':
        assert body.get('store') is False and not body.get('previous_response_id')
    if protocol == 'messages':
        assert body.get('max_tokens') == 4096, 'catalog Messages output limit not honored'
    assert f.token not in json.dumps(body), 'scope credential in inference JSON'


def invoke(f, name, model):
    return subprocess.run(
        [str(f.binary), 'ask', '--text', '--no-session', '--skills', 'none', '--no-search',
         '--approval', 'prompt', '-p', f'{name}:{model}', PROMPT],
        cwd=f.root, env=f.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=9,
    )


def assert_sdk(f, result, public_requests, label):
    assert result.returncode == 1 and not result.stdout, (label, result)
    assert json.loads(result.stderr) == SDK_ERROR, (label, result.stderr)
    assert not (f.requests or public_requests), (label, 'fallback path performed I/O')


def drive(binary, mode, protocol, model, suffix, encode):
    metadata = {}
    with OC(binary) as f, public_origin(metadata) as (mirror, public_requests):
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        configure(f, model, protocol, mirror, metadata)
        script = encode(REPLY)
        f.turns = [script]
        result = invoke(f, 'opencode-go', model)
        if mode == 'previous':
            assert_sdk(f, result, public_requests, protocol)
            assert f.turns == [script]
            print(f'OK previous {protocol} {model}: SDK required; zero I/O')
        else:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, (protocol, result)
            assert not f.turns, 'no successful scripted stream'
            check_scoped(f, protocol, model, suffix)
            check_public(public_requests, f.token)
            print(f'OK {mode} {protocol} {model}: v2 + scoped /models + isolated /api.json; '
                  f'POST {MOUNT + suffix}; answer verified')


def scoped_gaps(binary):
    # Version-specific, not evergreen: future native support may legitimately
    # grow. The unchanged fallback is observable here because the SDK is absent.
    for label in ('effort suffix', 'tagged proxy', 'configured models', 'aliased provider key'):
        metadata = {}
        base_model = 'catalog-responses-44'
        model = base_model + '-high' if label == 'effort suffix' else base_model
        name = 'opencode-go'
        with OC(binary) as f, public_origin(metadata) as (mirror, public_requests):
            configure(f, model, 'responses', mirror, metadata)
            config = f.config.read_text(encoding='utf-8')
            if label == 'effort suffix':
                f.catalog['data'].append({'id': base_model})
                model_rows = metadata['opencode-go']['models']
                model_rows[base_model] = dict(model_rows[model], id=base_model, reasoning_options=[
                    {'type': 'effort', 'values': ['high']},
                ])
            elif label == 'tagged proxy':
                config += '  tag: synthetic-tag\n'
            elif label == 'configured models':
                config = config.replace('    allowed_models:', f'    models: [{model}]\n    allowed_models:')
            else:
                name = 'fixture-go'
                config = (config.replace('  opencode-go:', f'  {name}:')
                          .replace('default_provider: opencode-go', f'default_provider: {name}')
                          .replace('providers: [opencode-go]', f'providers: [{name}]'))
            f.config.write_text(config, encoding='utf-8')
            f.turns = [resp(REPLY)]
            assert_sdk(f, invoke(f, name, model), public_requests, label)
            assert len(f.turns) == 1
        print(f'OK current gap ({label}): SDK required; zero I/O')

    # This version does not acquire file-based proxy credentials on the new
    # native route. Verify the fallback decision before even opening the file.
    metadata = {}
    model = 'file-reference-fixture'
    with OC(binary) as f, public_origin(metadata) as (mirror, public_requests):
        configure(f, model, 'responses', mirror, metadata)
        token = f.config.parent / 'synthetic-token'
        token.write_text(f.token + '\n', encoding='utf-8')
        token.chmod(0o600)
        config = f.config.read_text(encoding='utf-8').replace(f.token, token.as_uri())
        f.config.write_text(config, encoding='utf-8')
        with watch_effect(token, opens=True) as opened:
            assert_sdk(f, invoke(f, 'opencode-go', model), public_requests, 'file token')
            assert not opened()
        print('OK current gap (file token): SDK required; no token read or network I/O')


def family_boundary(binary):
    # Only a candidate-mode gap: if a family gains new reviewed IDs or an
    # explicit variant resolver, future versions can extend support. Here the
    # model is both exactly allowed AND listed; neither grants typo recovery.
    reserved = ('beam cat claude crouton deepseek gemini glm gpt grok hungerg hy '
                'iceman kimi longcat mimo minimax muse qwen space step subq').split()
    metadata = {}
    with OC(binary) as f, public_origin(metadata) as (mirror, public_requests):
        assert list(f.binary.parent.iterdir()) == [f.binary] and not f.binary.samefile(binary)
        for family in reserved:
            # Check both direct version attachment and the usual hyphen form.
            for suffix in ('-71.9-evaluation', '71.9-evaluation'):
                model = family.upper() + suffix
                configure(f, model, 'responses', mirror, metadata)
                f.turns = [resp(REPLY)]
                assert_sdk(f, invoke(f, 'opencode-go', model), public_requests, model)
                assert len(f.turns) == 1
        # Same version and metadata; a longer, unrelated alphabetic namespace
        # is not the reserved token. A broad startswith() guard would fail.
        model = 'GLMatrix-71.9-evaluation'
        configure(f, model, 'responses', mirror, metadata)
        result = invoke(f, 'opencode-go', model)
        assert result.returncode == 0 and result.stdout.strip() == REPLY and not f.turns, result
        check_public(public_requests, f.token)
        check_scoped(f, 'responses', model, '/responses')
    print(f'OK current gap: {len(reserved)} reserved stems, no HTTP for variants; distinct stem streamed')


def scoped_switches(binary):
    # Approval to start with this model is not native rebind authority. Both
    # selections are listed locally and remotely, so only that boundary differs.
    metadata = {}
    model, other = 'catalog-responses-44', 'catalog-alternative-44'
    with OC(binary) as f, public_origin(metadata) as (mirror, public_requests):
        configure(f, model, 'responses', mirror, metadata)
        f.env['TERM'] = 'xterm-256color'
        config = f.config.read_text(encoding='utf-8')
        config = config.replace(f'allowed_models: [{model}]', f'allowed_models: [{model}, {other}]')
        config = config.replace('\nproxy:', f'''
  alternative:
    type: openai_compatible
    model: secondary
    base_url: "{f.url}/v1"
    api_key: "synthetic-secondary"
proxy:''')
        f.config.write_text(config, encoding='utf-8')
        f.catalog['data'].append({'id': other})
        rows = metadata['opencode-go']['models']
        rows[other] = dict(rows[model], id=other)
        f.turns = [resp(REPLY), answer('Secondary reply.')]
        argv = [str(f.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'none',
                '-p', 'opencode-go:' + model]
        with Chat(argv, f.env, f.root) as chat:
            chat.expect('Type a message', idle_model=model, timeout=5)
            chat.send(PROMPT)
            chat.expect(REPLY, idle_model=model, timeout=5)
            chat.send('/model opencode-go:' + other)
            chat.expect('Model: opencode-go:' + other, timeout=5)
            chat.send('Try the alternate selection.')
            chat.expect(SDK_ERROR['message'], timeout=5)
            chat.send('/model alternative:secondary')
            chat.expect('Switched model to alternative:secondary', timeout=5)
            chat.send('/model opencode-go:' + model)
            chat.expect('model has no supported native OpenCode route', timeout=5)
            chat.send('Use the retained secondary binding.')
            chat.expect('Secondary reply.', idle_model='secondary', timeout=5)
            chat.quit()
        assert not f.turns
        assert [r['path'] for r in f.requests] == [DISCOVERY, MOUNT + '/models', MOUNT + '/responses',
                                                   '/v1/chat/completions']
        assert f.posts[0]['body']['model'] == model and f.posts[1]['body']['model'] == 'secondary'
        assert f.posts[1]['headers']['authorization'] == 'Bearer synthetic-secondary'
        assert f.token not in json.dumps(f.posts[1])
        check_public(public_requests, f.token)
    print('OK current gap: same-key and cross-provider rebind restrictions; retained secondary binding')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    opts = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not opts.binary.is_absolute() or not opts.binary.is_file() or not os.access(opts.binary, os.X_OK):
        cli.error('binary must be an absolute path to an existing executable')
    for case in CASES:
        drive(opts.binary.resolve(), opts.mode, *case)
    if opts.mode == 'current':
        scoped_gaps(opts.binary.resolve())
        family_boundary(opts.binary.resolve())
        scoped_switches(opts.binary.resolve())
