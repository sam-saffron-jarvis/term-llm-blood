#!/usr/bin/env python3
"""Standalone policy and dispatch checks against a disposable OpenCode Go peer."""

import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, call, gem, resp


PROVIDER = 'opencode-go'
WIRE = 'future-controls-44'
MODEL = WIRE + '-high'
PINNED = 'deepseek-v4.1-flash'
GET = ('GET', '/v1/models')
POST = ('POST', '/v1/chat/completions')
SDK_ERROR = 'could not launch the provider SDK adapter'
PROMPT = 'Check the synthetic controls fixture.'
REPLY = 'Controls fixture reply.'


def configure(f, *, model=MODEL, allowed=(), enabled=True, provider_type=PROVIDER,
              key=None, delegated=False):
    if key is None:
        key = f.token
    contents = f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {provider_type}
    enabled: {str(enabled).lower()}
    model: {model}
    base_url: "{f.url}/v1/"
    api_key: "{key}"
    allowed_models: {json.dumps(allowed)}
'''
    if delegated:
        contents += f'''proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [{PROVIDER}]
'''
    f.config.write_text(contents, encoding='utf-8')
    f.config.chmod(0o600)


def request(f, label, model, tools, scripts, private=''):
    f.requests.clear()
    f.posts.clear()
    f.turns[:] = scripts
    result = subprocess.run(
        [f.binary, 'ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
         '--approval', 'prompt', '--tools', tools, '-p', f'{PROVIDER}:{model}', PROMPT],
        cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
        text=True, capture_output=True, timeout=4,
    )
    output = result.stdout + result.stderr
    assert f.token not in output, (label, 'fixture credential leaked')
    assert not private or private not in output, (label, 'peer error body leaked')
    return result, [(r['method'], r['path']) for r in f.requests]


def ask(f, label, trace, *, model=MODEL, tools='none', scripts=(), error=None, private=''):
    result, observed = request(f, label, model, tools, scripts, private)
    output = result.stdout + result.stderr
    assert observed == list(trace), (label, observed, trace, result.returncode)
    for req in f.requests:
        assert req['headers'].get('authorization') == f'Bearer {f.token}', (label, 'missing bearer')
        assert f.token not in json.dumps(req['body']), (label, 'credential sent in payload')
        if req['method'] == 'GET':
            assert req['body'] is None, (label, 'unexpected discovery payload')
    if error is None:
        assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
        assert not f.turns, (label, 'fixture never sent expected turn')
    else:
        assert result.returncode == 1 and REPLY not in output, (label, result)
        assert SDK_ERROR not in output, (label, 'unexpected SDK fallback')
        if error:
            assert error.lower() in output.lower(), (label, result)
    return [post['body'] for post in f.posts]


def policy(f):
    configure(f, enabled=False, allowed=(MODEL,))
    ask(f, 'disabled before GET', (), error='disabled')

    configure(f, allowed=(WIRE,))
    ask(f, 'selector denied before GET', (), error='allowed_models')

    configure(f, allowed=(MODEL,))
    f.catalog = {'data': [{'id': MODEL}]}
    (body,) = ask(f, 'literal hit permitted', (GET, POST), scripts=[answer(REPLY)])
    assert body['model'] == MODEL and not body.get('reasoning_effort'), body

    # Change only the bound catalog response. Go's unknown-model semantics now
    # split the selector, but Blood must not let that rewrite escape the policy.
    f.catalog = {'data': [{'id': WIRE}]}
    ask(f, 'transformed wire ID denied after GET', (GET,), error='allowed_models')

    configure(f, allowed=(MODEL, WIRE))
    (body,) = ask(f, 'transformed wire ID permitted', (GET, POST), scripts=[answer(REPLY)])
    assert body['model'] == WIRE and body['reasoning_effort'] == 'high', body


def failures(f):
    configure(f)
    f.catalog = {'data': [{'id': MODEL}]}
    private = 'private-fixture-error'
    error_doc = {'error': {'message': f'{private} {f.token}'}}

    f.catalog_status = 503
    f.catalog = error_doc
    ask(f, 'catalog HTTP error', (GET,), error='503', private=private)
    f.catalog_status = 200
    f.catalog = {'data': error_doc}
    ask(f, 'malformed catalog shape', (GET,), error='catalog', private=private)

    f.catalog = {'data': [{'id': MODEL}]}
    status_error = (503, 'application/json', json.dumps(error_doc).encode())
    ask(f, 'chat HTTP error', (GET, POST), scripts=[status_error], error='503', private=private)
    truncated = (200, 'text/event-stream',
                 b'data: {"choices":[{"index":0,"delta":{"content":"partial"},"finish_reason":null}]}\n\n')
    ask(f, 'chat stream cut short', (GET, POST), scripts=[truncated], error='')


def protocol(f, model, shape):
    # Refusal before I/O or a fully verified protocol-specific exchange. An
    # attempted request, even a failed one, cannot take the refusal branch.
    scoped = shape is answer
    direct_key = 'synthetic-direct-only' if scoped else f.token
    configure(f, delegated=scoped, key=direct_key)
    f.catalog = {'data': [{'id': model}]}
    npm = '@ai-sdk/openai-compatible'
    f.metadata = {PROVIDER: {'npm': npm, 'models': {model: {'id': model, 'provider': {'npm': npm}}}}}
    result, trace = request(f, model, model, 'none', [shape(REPLY)])
    output = result.stdout + result.stderr
    assert direct_key not in output
    if not trace:
        assert result.returncode == 1 and SDK_ERROR in output and REPLY not in output, result
        assert not f.posts and len(f.turns) == 1
        return

    assert result.returncode == 0 and result.stdout.strip() == REPLY, (trace, result)
    assert SDK_ERROR not in output and not f.turns
    post, = f.posts
    body = post['body']
    assert PROMPT in json.dumps(body) and f.token not in json.dumps(body)
    if scoped:
        discovery = ('GET', '/_proxy/client/v2/providers')
        models = ('GET', '/fixture/oc/models')
        metadata = ('GET', '/api.json')
        chat = ('POST', '/fixture/oc/chat/completions')
        # Public metadata and bound availability may race, but neither can
        # receive the other origin's credential. No direct path or retries.
        assert trace in ([discovery, models, metadata, chat],
                         [discovery, metadata, models, chat]), trace
        assert direct_key not in json.dumps(f.requests)
        assert body['model'] == model and body['stream'] is True and 'messages' in body
    elif shape is gem:
        assert trace == [GET, ('POST', f'/v1/models/{model}:streamGenerateContent?alt=sse')], trace
        assert post['headers'].get('x-goog-api-key') == f.token
        assert 'contents' in body and 'messages' not in body and 'input' not in body
    else:
        assert shape is resp and trace == [GET, ('POST', '/v1/responses')], trace
        assert body['model'] == model and body['stream'] is True
        assert 'input' in body and 'messages' not in body
    for req in f.requests:
        if req['method'] == 'GET':
            assert req['body'] is None
        if req['path'] == '/api.json':
            assert 'authorization' not in req['headers'] and f.token not in json.dumps(req)
        else:
            assert req['headers'].get('authorization') == 'Bearer ' + f.token


def routes(f):
    protocol(f, 'Gemini-Future-Controls-44', gem)
    protocol(f, 'MuSe-SpArK-Future-Controls-44', resp)
    protocol(f, MODEL, answer)

    # A configured upstream sharing the name must still use its own adapter.
    configure(f, provider_type='openai_compatible')
    (body,) = ask(f, 'configured adapter handles the effort suffix', (POST,), scripts=[answer(REPLY)])
    assert body['model'] == WIRE and body['reasoning_effort'] == 'high', body
    assert body['stream'] is True, body

    configure(f, model=PINNED)
    (body,) = ask(f, 'pinned direct route unchanged', (POST,), model=PINNED,
                  scripts=[answer(REPLY)])
    assert body['model'] == PINNED and body['stream'] is True, body


def approvals(f):
    configure(f, allowed=(MODEL,))
    f.catalog = {'data': [{'id': MODEL}]}
    target = f.root / 'guarded-note.txt'
    original = b'Keep this disposable file unchanged.\n'
    target.write_bytes(original)
    before = target.stat()
    arguments = {'path': target.name, 'content': 'Unexpected write.\n'}
    call_id = 'write-approval'
    denial = call('write_file', arguments, ident=call_id)

    (disabled,) = ask(f, 'unsolicited call with tools disabled', (GET, POST),
                      scripts=[denial], error='tools are disabled')
    assert not disabled.get('tools'), 'tool-free request advertised tools'
    assert target.read_bytes() == original, 'unsolicited tool call changed fixture file'

    first, followup = ask(f, 'advertised write still needs approval', (GET, POST, POST),
                          tools='write_file', scripts=[denial, answer(REPLY)])
    assert all(body['model'] == MODEL for body in (first, followup))
    assert [(t['type'], t['function']['name']) for t in first['tools']] == [
        ('function', 'manage_workspace'), ('function', 'write_file'),
    ], first['tools']
    assistant, receipt = followup['messages'][-2:]
    assert followup['messages'][:-2] == first['messages'] and assistant['role'] == 'assistant'
    (invocation,) = assistant['tool_calls']
    assert invocation['id'] == call_id and invocation['function']['name'] == 'write_file'
    assert json.loads(invocation['function']['arguments']) == arguments
    assert receipt['role'] == 'tool' and receipt['tool_call_id'] == call_id
    assert 'interactive approval required' in receipt['content'].lower(), receipt
    assert target.read_bytes() == original, 'denied write changed fixture file'
    after = target.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for check in (policy, failures, routes, approvals):
        with OC(binary) as f:
            # OC physically copies just the CLI and supplies an isolated environment.
            assert list(f.binary.parent.iterdir()) == [f.binary]
            assert not f.binary.is_symlink() and not f.binary.samefile(binary)
            f.env['PATH'] = str(f.binary.parent)
            # Any public metadata call would instead hit this synthetic peer and
            # appear as an unexpected /api.json request.
            f.env['OPENCODE_CATALOG_BASE_URL'] = f.url
            check(f)
    print('OK: standalone route boundaries, terminal failures, model policy and approval denial')


if __name__ == '__main__':
    main()
