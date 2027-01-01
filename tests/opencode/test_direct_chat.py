#!/usr/bin/env python3
"""Standalone OpenCode launch vs. reviewer, profile ceiling and live switch."""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer, call
from test_model_switch_guardian import Chat, VERDICT, START


MODEL = 'foreground-high'
BASE = 'foreground'
OTHER = 'reviewer'
ALTERNATE = 'unpinned'
AUTH = 'synthetic-reviewer'


def configure(f):
    assert list(f.binary.parent.iterdir()) == [f.binary] and not f.binary.is_symlink()
    f.env.update(TERM='xterm-256color', PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
    f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    model: {MODEL}
    base_url: {f.url}/v1
    api_key: {f.token}
    allowed_models: [{MODEL}, {BASE}, {ALTERNATE}]
  other:
    type: openai_compatible
    model: {OTHER}
    base_url: {f.url}/v1
    api_key: {AUTH}
guardian:
  provider: other
  model: {OTHER}
  timeout_seconds: 5
''', encoding='utf-8')
    f.config.chmod(0o600)
    f.catalog = {'data': [{'id': BASE}]}


def ceiling(f):
    # The provider permits both spelling variants. Only the launch selector,
    # not a shortened wire model, is on the built-in agent's allowlist.
    with f.config.open('a', encoding='utf-8') as file:
        file.write(f'''agents:
  preferences:
    developer:
      allowed_models: ["opencode-go:{MODEL}"]
''')
    args = ('ask', '--text', '--no-session', '--skills', 'none', '--tools', 'none',
            '-p', f'opencode-go:{MODEL}', '@developer', 'Check the fixture.')
    result = f.run(*args)
    assert result.returncode == 1 and 'agent model is not permitted by allowed_models' in (
        result.stderr + result.stdout), result
    assert [r['path'] for r in f.requests] == ['/v1/models']
    f.catalog = {'data': [{'id': MODEL}]}
    f.turns = [answer('Permitted literal.')]
    result = f.run(*args)
    assert result.returncode == 0 and result.stdout.strip() == 'Permitted literal.', result
    assert [r['path'] for r in f.requests] == ['/v1/models', '/v1/models', '/v1/chat/completions']
    assert f.posts[0]['body']['model'] == MODEL


def denied_switches(chat, f):
    # These IDs violate the provider policy regardless of which transports
    # exist. Neither same-key nor cross-provider denial may submit a turn.
    chat.send('/model opencode-go:forbidden-other')
    chat.expect('allowed_models')
    assert len(f.requests) == 4
    chat.send(f'/model other:{OTHER}')
    chat.expect(f'Switched model to other:{OTHER}')
    chat.send('/model opencode-go:forbidden-other')
    chat.expect('allowed_models')
    assert len(f.requests) == 4


def guardian(f, switch_checks=denied_switches):
    target = f.root / 'not-authorized.txt'
    f.turns = [call('write_file', {'path': target.name, 'content': 'must not write'}, 'fixture-call'),
               answer(json.dumps(VERDICT)), answer('Received the denial.'), answer('Still on other.')]
    args = [str(f.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', f'opencode-go:{MODEL}']
    with Chat(args, f.env, f.root) as chat:
        chat.expect('Type a message', idle_model=MODEL)
        chat.send('Exercise the denial fixture. Do not write files.')
        chat.expect('Received the denial.', idle_model=MODEL)
        assert not target.exists() and len(f.posts) == 3
        proposal, review, follow_up = [r['body'] for r in f.posts]
        for body in (proposal, follow_up):
            assert body['model'] == BASE and body['reasoning_effort'] == 'high'
        assert review['model'] == OTHER and START in json.dumps(review['messages'])
        assert not review.get('tools') and START not in json.dumps(follow_up['messages'])
        receipt, = [m for m in follow_up['messages'] if m['role'] == 'tool']
        assert receipt['tool_call_id'] == 'fixture-call' and receipt['content'].startswith(
            'Error [PERMISSION_DENIED]: guardian denied this action: ')
        switch_checks(chat, f)
        chat.send('Stay on the other route.')
        chat.expect('Still on other.', idle_model=OTHER)
        chat.quit()
    assert not target.exists() and not f.turns
    assert [r['path'] for r in f.requests] == ['/v1/models'] + ['/v1/chat/completions'] * 4
    assert [r['headers']['authorization'] for r in f.requests] == [
        'Bearer ' + key for key in (f.token, f.token, AUTH, f.token, AUTH)]
    assert f.posts[-1]['body']['model'] == OTHER


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for check in (ceiling, guardian):
        with OC(sys.argv[1]) as fixture:
            configure(fixture)
            check(fixture)
    print('PASS: agent wire-model ceiling, PTY Guardian denial, live rebind boundaries')
