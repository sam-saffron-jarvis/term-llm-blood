"""Synthetic installed T52 profile and scripts, shared by the two PTY tests."""

import json
from pathlib import Path


AGENT = 't52-observatory'
LOCAL_TOOLS = ('read_file', 'glob', 'grep', 'edit_file', 'write_file', 'shell')
MEMORY_TOOLS = ('memory_recall', 'memory_inspect')
STARTUP_PROMPT = 'y/N (Enter or Esc declines)'
RECALL_ARGS = {'queries': ['recent beacon', 'exhibit log'], 'mode': 'focus',
               'path_prefix': 'fragments/exhibits', 'max_chars': 2000}
INSPECT_ARGS = {'path': 'fragments/exhibits/observatory/beacon.md'}
RECALL_RECEIPT = 'memory-recall.receipt'
INSPECT_RECEIPT = 'memory-inspect.receipt'
RECALL_RESULT = {'ok': True, 'matches': [{'path': INSPECT_ARGS['path'],
                                          'snippet': 'T52 amethyst beacon'}]}
INSPECT_RESULT = {'ok': True, 'path': INSPECT_ARGS['path'], 'text': 'T52 Moon Room catalogue'}
SYSTEM = 'You are the synthetic T52 observatory guide.'
PLATFORM = 'Use the observatory visitor chat voice.'


def declarations():
    recall = {
        'queries': {'type': 'array', 'minItems': 1, 'maxItems': 4,
                    'items': {'type': 'string', 'minLength': 2}},
        'mode': {'type': 'string', 'enum': ['focus', 'broad']},
        'path_prefix': {'type': 'string'},
        'max_chars': {'type': 'integer', 'minimum': 2000, 'maximum': 40000},
    }
    path = {'path': {'type': 'string', 'description': 'fragments/<category>/<name>.md'}}
    return [
        {'name': name, 'description': f'Synthetic declaration for {name}',
         'script': f'scripts/{name}.py', 'call': 'json', 'timeout_seconds': timeout,
         'env': {'MEMORY_AGENT': AGENT}, 'input': {'type': 'object', 'properties': properties,
                                                  'required': [required], 'additionalProperties': False}}
        for name, timeout, properties, required in (
            ('memory_recall', 45, recall, 'queries'),
            ('memory_inspect', 15, path, 'path'),
            ('memory_write', 15, path, 'path'),
        )
    ]


def put(path, text):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o600)


def install(fixture, root, *, enabled=None, disabled=(), old=False):
    """Install in the fixture's replacement environment; return the bundle path."""
    env = fixture.env
    for key in ('XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        Path(env[key]).mkdir(mode=0o700)
    for key in ('XDG_RUNTIME_DIR', 'TMPDIR', 'PATH'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    env.update(TERM_LLM_OFFLINE='1', TZ='UTC', XDG_CONFIG_DIRS=env['XDG_CONFIG_HOME'],
               XDG_DATA_DIRS=env['XDG_DATA_HOME'], T52_AMBIENT='must not reach memory scripts')
    peer = env.pop('OLLAMA_HOST')
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env[key] = env[key.lower()] = peer
    env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'

    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
    with (config / 'config.yaml').open('a', encoding='utf-8') as out:
        out.write('chat:\n  approval_mode: prompt\nskills:\n  enabled: false\n')
    agents = config / 'agents'
    agents.mkdir(mode=0o700)
    bundle = agents / AGENT
    bundle.mkdir(mode=0o700)
    custom = declarations()
    if old:
        custom[0] = dict(custom[0], name='old_log')
        custom[1] = dict(custom[1], name='old_entry')
    if enabled is None:
        extra = ('spawn_agent', 'session_search', 'run_agent_script', 'view_image')
        enabled = None if disabled else (*LOCAL_TOOLS, *extra)
    manifest = f'''\
name: {AGENT}
description: Synthetic T52 observatory profile
platform_messages: {{chat_developer_message: {json.dumps(PLATFORM)}}}
max_turns: 200
session_history: true
spawn: {{max_parallel: 6}}
tools:
  enabled: {json.dumps(enabled)}
  disabled: {json.dumps(disabled)}
  custom: {json.dumps(custom)}
shell: {{auto_run: true, allow: ['*']}}
search: true
memory: {{insights_expansion: true}}
project_instructions: 'false'
'''
    put(bundle / 'agent.yaml', manifest)
    put(bundle / 'system.md', SYSTEM + '\n')
    scripts = bundle / 'scripts'
    scripts.mkdir(mode=0o700)
    put(scripts / 't52_synthetic_payload.py', f'RECALL = {RECALL_RESULT!r}\nINSPECT = {INSPECT_RESULT!r}\n')
    put(fixture.cwd / 't52_synthetic_payload.py', 'raise RuntimeError("unexpected workspace import")\n')
    for name, symbol, receipt in (
        ('memory_recall', 'RECALL', RECALL_RECEIPT),
        ('memory_inspect', 'INSPECT', INSPECT_RECEIPT),
    ):
        put(scripts / f'{name}.py', f'''\
import json
import os
from pathlib import Path
import sys
from t52_synthetic_payload import {symbol}

assert os.environ['MEMORY_AGENT'] == {AGENT!r}
assert os.environ['HOME'] == {str(fixture.home)!r}
assert 'T52_AMBIENT' not in os.environ and 'HTTP_PROXY' not in os.environ
with (Path.home() / {receipt!r}).open('x', encoding='utf-8') as log:
    json.dump(json.load(sys.stdin), log)
print(json.dumps({symbol}))
''')
    return bundle
