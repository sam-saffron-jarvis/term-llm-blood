#!/usr/bin/env python3
"""Standalone direct OpenCode Go Gemini on a synthetic loopback server."""

import json
from pathlib import Path
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from opencode_fixture import OC, gcall, gem, gevent


BASE = 'GeMiNi-Fixture/Shard:rev'
MODEL = BASE + '-MaX'
BASE_PATH = '/v1/models/GeMiNi-Fixture%2FShard:rev'
OPERATION = ':streamGenerateContent?alt=sse'
PROMPT = 'Check the synthetic Gemini fixture.'


def configure(f, binary, catalog):
    # OC creates an empty, private bin/ and physically copies only the CLI.
    assert list(f.binary.parent.iterdir()) == [f.binary]
    assert not f.binary.is_symlink() and not f.binary.samefile(binary)
    f.env['PATH'] = str(f.binary.parent)
    f.env['OPENCODE_CATALOG_BASE_URL'] = f.url
    f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    base_url: "{f.url}/v1/"
    api_key: "{f.token}"
    model: "{MODEL}"
    allowed_models: ["{MODEL}", "{BASE}"]
''', encoding='utf-8')
    f.config.chmod(0o600)
    f.catalog = {'data': [{'id': catalog, 'protocol': 'responses', 'limit': {'output': 1}}]}
    f.metadata = {'opencode-go': {'models': {MODEL: {'provider': {'npm': '@ai-sdk/openai'}}}}}


def ask(f, tools='none'):
    return f.run('ask', '--porcelain', '--no-spinner', '--no-search', '--no-session',
                 '--skills', 'none', '--tools', tools, '-p', f'opencode-go:{MODEL}', PROMPT)


def check_requests(f, paths):
    assert [(r['method'], r['path']) for r in f.requests] == (
        [('GET', '/v1/models')] + [('POST', path + OPERATION) for path in paths]
    ), f.requests
    get = f.requests[0]
    assert get['body'] is None and 'x-goog-api-key' not in get['headers'], get
    assert 'x-api-key' not in get['headers']
    session = get['headers'].get('x-opencode-session', '')
    assert session.strip(), get
    for r in f.requests:
        h = r['headers']
        assert h.get('authorization') == 'Bearer ' + f.token, h
        assert h.get('x-opencode-client') == 'term-llm', h
        assert h.get('x-opencode-session') == session, h
        assert f.token not in r['path'] and f.token not in json.dumps(r['body'])
    for post in f.posts:
        h, body = post['headers'], post['body']
        assert h.get('x-goog-api-key') == f.token and 'x-api-key' not in h, h
        assert h.get('accept') == 'text/event-stream', h
        assert h.get('content-type', '').split(';', 1)[0] == 'application/json', h
        assert not ({'model', 'stream', 'input', 'messages', 'reasoning_effort'} & body.keys()), body
        assert any(part.get('text') == PROMPT for item in body['contents'] if item['role'] == 'user'
                   for part in item['parts']), body
    assert not f.turns
    assert list(f.binary.parent.iterdir()) == [f.binary]


def live_hit_and_signed_replay(binary):
    with OC(binary) as f:
        # A real availability hit is case-insensitive and wins over suffix splitting.
        configure(f, binary, f' {MODEL.lower()} ')
        signature = 'Zml4dHVyZS1zaWduYXR1cmU='
        thought = 'Private fixture thought must never become text.'
        secret_line = 'This line was read locally: ' + uuid4().hex
        original = f'excluded first line\n{secret_line}\nexcluded last line\n'
        note = f.root / 'notes.txt'
        note.write_text(original, encoding='utf-8')
        args = {'path': note.name, 'start_line': 2, 'end_line': 2}
        ident = 'fixture-gemini-1'
        first = [gevent([{'thought': True, 'text': thought}], finish='')]
        first += gcall('read_file', args, ident, signature)
        f.turns = [first, [gevent([{'text': 'Direct Gemini '}], finish=''), *gem('stream complete.')]]
        result = ask(f, 'read_file')
        assert result.returncode == 0, (result, f.requests)
        assert result.stdout.strip() == 'Direct Gemini stream complete.', result
        for marker in (signature, thought, secret_line, f.token):
            assert marker not in result.stdout + result.stderr
        check_requests(f, [BASE_PATH + '-MaX', BASE_PATH + '-MaX'])

        initial, replay = [r['body'] for r in f.posts]
        for body in (initial, replay):
            assert not body.get('generationConfig', {}).get('thinkingConfig'), body
            assert thought not in json.dumps(body), body
        assert secret_line not in json.dumps(initial) and signature not in json.dumps(initial)
        parts = [(item['role'], part) for item in replay['contents'] for part in item['parts']]
        assert [(role, part) for role, part in parts if 'functionCall' in part] == [('model', {
            'thoughtSignature': signature, 'functionCall': {'id': ident, 'name': 'read_file', 'args': args},
        })], parts
        assert [(role, part) for role, part in parts if 'functionResponse' in part] == [('user', {
            'thoughtSignature': signature, 'functionResponse': {
                'id': ident, 'name': 'read_file', 'response': {'output': '2: ' + secret_line},
            },
        })], parts
        assert note.read_text(encoding='utf-8') == original


def live_miss(binary):
    with OC(binary) as f:
        configure(f, binary, BASE.lower())
        f.turns = [gem('Suffix mapped.')]
        result = ask(f)
        assert result.returncode == 0 and result.stdout.strip() == 'Suffix mapped.', (result, f.requests)
        check_requests(f, [BASE_PATH])
        assert f.posts[0]['body']['generationConfig']['thinkingConfig'] == {'thinkingLevel': 'HIGH'}


def stream_failure(binary):
    with OC(binary) as f:
        configure(f, binary, MODEL)
        redacted = 'private upstream details ' + f.token
        f.turns = [[{'error': {'code': 503, 'status': 'UNAVAILABLE', 'message': redacted}}],
                   gem('Unexpected retry.')]
        result = ask(f)
        output = result.stdout + result.stderr
        assert result.returncode != 0 and 'not retried' in output, (result, f.requests)
        assert not any(marker in output for marker in (f.token, redacted, 'Unexpected retry.'))
        assert f.turns == [gem('Unexpected retry.')], f.turns
        f.turns.clear()
        check_requests(f, [BASE_PATH + '-MaX'])


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for check in (live_hit_and_signed_replay, live_miss, stream_failure):
        check(binary)
    print('PASS: direct Gemini path encoding, headers, live resolution, signed tool replay, and terminal failure')
