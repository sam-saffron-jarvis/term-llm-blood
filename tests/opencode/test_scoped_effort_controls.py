#!/usr/bin/env python3
"""Exercise delegated OpenCode Go effort boundaries against disposable loopback peers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, rcall, resp
from test_scoped_controls import Catalog


BASE = 'quartz-controls-83'
SELECTED = BASE + '-high'
OTHER = 'oxide-controls-83'
PROMPT = 'Check the synthetic effort boundary.'
REPLY = 'Synthetic effort boundary confirmation.'
DIRECT_KEY = 'synthetic-controls-direct-key'
PRIVATE_ERROR = 'synthetic-controls-private-diagnostic'
SDK_ERROR = 'could not launch the provider SDK adapter'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SCOPED = ('GET', '/fixture/oc/models')
PUBLIC = ('GET', '/metadata/api.json')
RESPONSES = ('POST', '/fixture/oc/responses')
BOUND = (DISCOVERY, SCOPED)


def configure(f, public, *, local=(SELECTED, BASE), remote=(SELECTED, BASE), role=None,
              available=(BASE,)):
    text = f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {SELECTED}
    base_url: "{f.url}/v1"
    api_key: "{DIRECT_KEY}"
    allowed_models: {json.dumps(local)}
proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
'''
    if role is not None:
        role_rules = json.dumps(['opencode-go:' + model for model in role])
        text += f'''agents:
  preferences:
    developer:
      allowed_models: {role_rules}
'''
    f.config.write_text(text, encoding='utf-8')
    f.config.chmod(0o600)
    f.discovery['providers'][0]['config'] = {'type': 'opencode-go', 'allowed_models': list(remote)}
    f.catalog = {'data': [{'id': model} for model in available]}
    # For the selector/base collision, both identities have metadata and both
    # can use Responses. The catalog row, not the spelling, decides if high is
    # the model's name or an effort setting on the base.
    public.body = json.dumps({'opencode-go': {'npm': '@ai-sdk/openai', 'models': {
        BASE: {'id': BASE, 'reasoning_options': [{'type': 'effort', 'values': ['high']}]},
        SELECTED: {'id': SELECTED},
    }}}).encode()


def ask(f, public, label, expected, *, selected=SELECTED, public_get=False, turns=(),
        outcome=None, role=False, tools='none', wire_model=BASE, effort='high'):
    f.requests.clear()
    f.posts.clear()
    public.requests.clear()
    backup = resp(REPLY)
    f.turns[:] = [*turns, backup]
    result = subprocess.run(
        [str(f.binary), 'ask', '--porcelain', '--no-session', '--no-search', '--no-spinner',
         '--approval', 'prompt', '--skills', 'none', '--tools', tools,
         '-p', f'opencode-go:{selected}', *(['@developer'] if role else []), PROMPT],
        cwd=f.root, env=f.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=6,
    )
    output = result.stdout + result.stderr
    assert not any(value in output for value in (DIRECT_KEY, f.token, PRIVATE_ERROR, SDK_ERROR)), (label, result)
    private_trace = [(r['method'], r['path']) for r in f.requests]
    assert private_trace == list(expected), (label, private_trace, result)
    public_trace = [(method, path) for method, path, _, _ in public.requests]
    # Some policy denials can be detected without protocol metadata; in those
    # cases whether metadata was needed to disambiguate is not the invariant.
    permitted_public = [[], [PUBLIC]] if public_get is None else [[PUBLIC] if public_get else []]
    assert public_trace in permitted_public, (label, public_trace)
    for _, _, headers, payload in public.requests:
        assert not payload and not {'authorization', 'proxy-authorization', 'x-api-key',
                                    'x-goog-api-key', 'x-opencode-session'} & headers.keys(), label
    for request in f.requests:
        assert request['headers'].get('authorization') == 'Bearer ' + f.token, (label, request['path'])
        if request['method'] == 'GET':
            assert request['body'] is None, label
    assert f.turns == [backup], (label, 'a scripted turn was skipped or retried')
    if outcome is None:
        assert result.returncode == 0 and result.stdout.strip() == REPLY, (label, result)
    else:
        assert result.returncode != 0 and REPLY not in output, (label, result)
        assert outcome.lower() in output.lower(), (label, result)
    bodies = [post['body'] for post in f.posts]
    for body in bodies:
        assert body['model'] == wire_model and body['stream'] is True and body.get('store') is False, (label, body)
        assert body.get('reasoning', {}).get('effort') == effort, (label, body)
        assert PROMPT in json.dumps(body) and f.token not in json.dumps(body), label
    if bodies:
        session = f.posts[0]['headers'].get('x-opencode-session')
        assert session and all(post['headers'].get('x-opencode-session') == session for post in f.posts), label
    return bodies


def approval_ceiling(f, public):
    configure(f, public, local=(BASE,))
    ask(f, public, 'local base-only allowlist rejects selector', (), outcome='allowed_models')
    configure(f, public, local=(SELECTED,))
    ask(f, public, 'local variant-only allowlist rejects base selection', (), selected=BASE,
        outcome='allowed_models')
    ask(f, public, 'local variant-only allowlist rejects transformed base', BOUND,
        public_get=None, outcome='allowed_models')

    configure(f, public, remote=(BASE,))
    ask(f, public, 'discovery base-only allowlist rejects selector', (DISCOVERY,), outcome='allowed_models')
    configure(f, public, remote=(SELECTED,))
    ask(f, public, 'discovery variant-only allowlist rejects transformed base', BOUND,
        public_get=None, outcome='allowed_models')

    configure(f, public, role=(BASE,))
    ask(f, public, 'role base-only allowlist rejects selector', (), role=True, outcome='allowed_models')
    configure(f, public, role=(SELECTED,))
    ask(f, public, 'role variant-only allowlist rejects transformed base', BOUND,
        public_get=None, role=True, outcome='allowed_models')

    configure(f, public, local=(SELECTED,), remote=(SELECTED,), role=(SELECTED,), available=(BASE, SELECTED))
    ask(f, public, 'literal selector does not require approval for unrelated base', (*BOUND, RESPONSES),
        role=True, public_get=True, turns=[resp(REPLY)], wire_model=SELECTED, effort=None)
    configure(f, public, role=(SELECTED, BASE))
    ask(f, public, 'same selector is an approved variant with both representations allowed',
        (*BOUND, RESPONSES), role=True, public_get=True, turns=[resp(REPLY)])

    mixed = BASE + '-HiGh'
    ask(f, public, 'case-insensitive metadata does not widen local approval', (),
        selected=mixed, outcome='allowed_models')
    configure(f, public, local=(SELECTED, BASE, mixed))
    ask(f, public, 'case-insensitive metadata does not widen discovery approval', (DISCOVERY,),
        selected=mixed, outcome='allowed_models')
    configure(f, public, local=(SELECTED, BASE, mixed), remote=(SELECTED, BASE, mixed))
    ask(f, public, 'explicit approval for the mixed-case selector admits the same effort',
        (*BOUND, RESPONSES), selected=mixed, public_get=True, turns=[resp(REPLY)])


def availability_and_terminal_errors(f, public):
    configure(f, public, available=(OTHER,))
    ask(f, public, 'public catalog alone cannot authorize a variant', BOUND, public_get=None, outcome='')

    configure(f, public)
    # A recognized first effort must not mask malformed public metadata or
    # trigger an alternate protocol, even for a locally approved model.
    advertised = json.loads(public.body)
    row = advertised['opencode-go']['models'][BASE]
    row['reasoning_options'][0]['values'] = ['high', 3]
    public.body = json.dumps(advertised).encode()
    ask(f, public, 'malformed effort metadata', BOUND, public_get=True, outcome='metadata')

    configure(f, public)
    private = json.dumps({'error': {'message': PRIVATE_ERROR + ' ' + f.token}}).encode()
    ask(f, public, 'rate-limited bound variant is not retried or rerouted', (*BOUND, RESPONSES),
        public_get=True, turns=[(429, 'application/json', private)], outcome='429')
    partial = b'data: ' + json.dumps(resp('An unfinished synthetic stream.')[0]).encode() + b'\n\n'
    ask(f, public, 'truncated bound variant is not retried or rerouted', (*BOUND, RESPONSES),
        public_get=True, turns=[(200, 'text/event-stream', partial)], outcome='')
    ask(f, public, 'same bound variant succeeds with a complete stream', (*BOUND, RESPONSES),
        public_get=True, turns=[resp(REPLY)])


def tool_approval(f, public):
    configure(f, public)
    target = f.root / 'approval-note.txt'
    target.write_bytes(b'Keep this disposable file unchanged.\n')
    original = target.read_bytes(), target.stat().st_mtime_ns
    call_id = 'call_controls_write'
    proposal = rcall('write_file', {'path': target.name, 'content': 'Unapproved fixture write.\n'}, ident=call_id)
    disabled, = ask(f, public, 'effort does not enable an unsolicited tool', (*BOUND, RESPONSES),
                    public_get=True, turns=[proposal], outcome='tools are disabled')
    assert not disabled.get('tools')
    offered, follow = ask(f, public, 'effortful continuation retains write approval',
                          (*BOUND, RESPONSES, RESPONSES), public_get=True, tools='write_file',
                          turns=[proposal, resp(REPLY)])
    assert any(tool.get('name') == 'write_file' for tool in offered['tools'])
    receipt, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert receipt['call_id'] == call_id and 'interactive approval required' in receipt['output'].lower()
    assert (target.read_bytes(), target.stat().st_mtime_ns) == original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    args = parser.parse_args()
    binary = args.binary
    if not __debug__ or not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error('enable assertions and supply an absolute path to an executable')
    with OC(binary.resolve()) as f, Catalog().listen() as public:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            f.env[key] = f.env[key.lower()] = public.origin
        f.env['NO_PROXY'] = f.env['no_proxy'] = '127.0.0.1'
        approval_ceiling(f, public)
        availability_and_terminal_errors(f, public)
        tool_approval(f, public)
    print('PASS: delegated effort exact approvals, scoped availability, terminal failures, and denied writes')


if __name__ == '__main__':
    main()
