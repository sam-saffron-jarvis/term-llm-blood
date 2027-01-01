#!/usr/bin/env python3
"""Verify delegated OpenCode Go boundaries with standard YAML options and real loopback I/O."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, rcall, resp
from test_scoped_controls import Catalog


BASE = 'zircon-boundary-91'
SELECTOR = BASE + '-high'
RESERVED = 'gemini-fixture-unpinned-91'
REVIEWER = 'zircon-reviewer-unapproved-91'
PROMPT = 'Check this synthetic delegated request.'
REPLY = 'Synthetic delegated request completed.'
DIRECT_KEY = 'synthetic-b8j-direct-unused'
PRIVATE_ERROR = 'synthetic-b8j-private-peer-error'
TOKEN = 'sk-tlp-' + '76543210fedcba98' * 4
TAG = 'offline.boundary-1'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SCOPED = ('GET', '/fixture/oc/models')
PUBLIC = ('GET', '/metadata/api.json')
INFER = ('POST', '/fixture/oc/responses')
BOUND = (DISCOVERY, SCOPED)


def configure(f, public, *, local=(BASE, SELECTOR), delegated=(BASE, SELECTOR), guardian=False):
    f.token = f'{TOKEN}.{TAG}'
    config = f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {BASE}
    models: [{BASE}, {SELECTOR}, {RESERVED}]
    allowed_models: {json.dumps(local)}
    base_url: "{f.url}/v1"
    api_key: "{DIRECT_KEY}"
proxy:
  url: "{f.url}"
  token: "{TOKEN}"
  providers: [opencode-go]
  tag: {TAG}
'''
    if guardian:
        config += f'''guardian:
  provider: opencode-go
  model: {REVIEWER}
'''
    f.config.write_text(config, encoding='utf-8')
    f.config.chmod(0o600)
    f.discovery['providers'][0]['config'] = {'type': 'opencode-go', 'allowed_models': list(delegated)}
    f.catalog = {'data': [{'id': model} for model in (BASE, RESERVED)]}
    # The public metadata selects Responses but has no authority to retarget
    # inference to its own (numeric loopback) origin.
    public.body = json.dumps({'opencode-go': {'npm': '@ai-sdk/openai', 'models': {
        model: {'id': model, 'provider': {'endpoint': public.origin + '/decoy/responses'},
                'reasoning_options': [{'type': 'effort', 'values': ['high']}]}
        for model in (BASE, RESERVED)
    }}}).encode()


def ask(f, public, label, expected, *, selected=SELECTOR, metadata=False, turns=(),
        error=None, approval='prompt', tools='none'):
    f.requests.clear()
    f.posts.clear()
    public.requests.clear()
    # Any accidental second submission that makes it through would receive
    # this valid response rather than failing with an empty script.
    backup = resp(REPLY)
    f.turns[:] = [*turns, backup]
    result = subprocess.run(
        [f.binary, 'ask', '--text', '--no-session', '--no-search', '--no-spinner',
         '--skills', 'none', '--approval', approval, '--tools', tools,
         '-p', f'opencode-go:{selected}', PROMPT],
        cwd=f.root, env=f.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5,
    )
    output = result.stdout + result.stderr
    assert all(value not in output for value in (TOKEN, DIRECT_KEY, PRIVATE_ERROR)), label
    trace = [(request['method'], request['path']) for request in f.requests]
    assert trace == list(expected), (label, trace, result)
    # Whether the metadata GET was needed to reject a transformed wire ID is
    # not a policy invariant. No requests other than that GET are allowed.
    public_trace = [(method, path) for method, path, _, _ in public.requests]
    public_expected = ([], [PUBLIC]) if metadata is None else ([PUBLIC] if metadata else [],)
    assert public_trace in public_expected, (label, public_trace)
    for _, _, headers, body in public.requests:
        assert not body and not {'authorization', 'proxy-authorization', 'x-api-key',
                                 'x-goog-api-key', 'session_id', 'cookie'} & headers.keys(), label
        assert not any(key.startswith(('x-opencode-', 'x-term-llm-proxy')) for key in headers), label
        assert all(value not in json.dumps(headers) for value in (TOKEN, DIRECT_KEY, PROMPT)), label
    for request in f.requests:
        assert request['headers'].get('authorization') == f'Bearer {f.token}', (label, request['path'])
        body = request['body']
        if request['method'] == 'GET':
            assert body is None, label
        else:
            assert body['model'] == BASE and body['stream'] is True and body['store'] is False, (label, body)
            assert body.get('reasoning', {}).get('effort') == 'high', (label, body)
            assert all(value not in json.dumps(body) for value in (TOKEN, DIRECT_KEY)), label
    assert f.turns == [backup], (label, 'unexpected submission or retry')
    if error is None:
        assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
    else:
        assert result.returncode != 0 and REPLY not in output, (label, result)
        assert not error or error.lower() in output.lower(), (label, result)
    # This is about behavior on an admitted route, not a statement that
    # unsupported selectors must retain a particular missing-SDK diagnostic.
    if expected:
        assert 'could not launch the provider SDK adapter' not in output, (label, result)
    return [request['body'] for request in f.posts]


def model_controls(f, public):
    configure(f, public, local=(BASE,))
    ask(f, public, 'scalar models cannot grant a locally denied selector', (), error='allowed_models')
    configure(f, public, local=(SELECTOR,))
    ask(f, public, 'scalar models cannot grant a locally denied wire ID', BOUND,
        metadata=None, error='allowed_models')
    configure(f, public, delegated=(BASE,))
    ask(f, public, 'tagged discovery denies an unapproved selector', (DISCOVERY,), error='allowed_models')
    configure(f, public, delegated=(SELECTOR,))
    ask(f, public, 'tagged discovery denies an unapproved wire ID', BOUND,
        metadata=None, error='allowed_models')
    configure(f, public, local=(BASE, SELECTOR, RESERVED), delegated=(BASE, SELECTOR, RESERVED))
    ask(f, public, 'advertising an unknown reserved family ID does not start native discovery', (),
        selected=RESERVED, error='')
    body, = ask(f, public, 'the same tagged authority streams the permitted selector', (*BOUND, INFER),
                metadata=True, turns=[resp(REPLY)])
    assert PROMPT in json.dumps(body)


def guardian_controls(f, public):
    configure(f, public, guardian=True)
    target = f.root / 'boundary-note.txt'
    target.write_bytes(b'Unchanged synthetic note.\n')
    before = target.read_bytes(), target.stat().st_mtime_ns
    proposal = rcall('write_file', {'path': target.name, 'content': 'Unapproved write.\n'},
                     ident='call_b8j_boundary')
    ask(f, public, 'foreground route cannot grant the disallowed Guardian model', (),
        approval='auto', tools='write_file', error='auto approval unavailable')
    offered, follow = ask(f, public, 'explicit prompt mode does not apply a noninteractive write',
                          (*BOUND, INFER, INFER), metadata=True, turns=[proposal, resp(REPLY)],
                          tools='write_file')
    assert any(tool['name'] == 'write_file' for tool in offered['tools'])
    receipt, = [item for item in follow['input'] if item['type'] == 'function_call_output']
    assert receipt['call_id'] == 'call_b8j_boundary' and 'interactive approval required' in receipt['output'].lower()
    assert (target.read_bytes(), target.stat().st_mtime_ns) == before
    first, second = (post['headers'].get('x-opencode-session') for post in f.posts)
    assert first and first == second


def terminal_failure(f, public):
    configure(f, public)
    denied = json.dumps({'error': {'message': f'{PRIVATE_ERROR} {TOKEN}'}}).encode()
    ask(f, public, 'the bound POST failure is not retried or sent by another route', (*BOUND, INFER),
        metadata=True, turns=[(429, 'application/json', denied)], error='429')
    ask(f, public, 'the same tagged binding streams a complete response', (*BOUND, INFER),
        metadata=True, turns=[resp(REPLY)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    binary = parser.parse_args().binary
    if not __debug__ or not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error('enable assertions and supply an absolute path to an executable')
    with OC(binary.resolve()) as f, Catalog().listen() as public:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            f.env[key] = f.env[key.lower()] = public.origin
        f.env['NO_PROXY'] = f.env['no_proxy'] = '127.0.0.1'
        model_controls(f, public)
        guardian_controls(f, public)
        terminal_failure(f, public)
    print('PASS: scoped OpenCode Go YAML preserves exact model checks, Guardian, approvals and terminal dispatch')


if __name__ == '__main__':
    main()
