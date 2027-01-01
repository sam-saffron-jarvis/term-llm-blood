#!/usr/bin/env python3
"""Native ask agent/skill journey, including the synthetic Responses adapter."""
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
from time import monotonic

from ask_driver import Ask, tool
from chatgpt_driver import GPT

BASE = '.config/term-llm/'
AGENT = BASE + 'agents/reviewer/'
SYSTEM = 'PROFILE SYSTEM ONLY'
DEFAULT = 'Profile default question'
KEY = 'ledger'
SKILL_BODY = 'SKILL-BODY-CANARY $ARGUMENTS[0] $ARGUMENTS'
CONFIG = '''ask:
  instructions: Config fallback
  model: config-model
agents:
  use_builtin: false
  preferences:
    reviewer:
      model: preferred-model
      tools_enabled: [read_file, grep]
    Display label:
      model: wrong-identity
skills:
  always_enabled: [secret, manual, ledger, missing]
  never_auto: [secret]
'''


def skill(name, description, body=SKILL_BODY, extra=''):
    return f'---\nname: {name}\ndescription: {description}\n{extra}---\n{body}\n'


FILES = {
    AGENT + 'agent.yaml': f'''name: Display label
description: Local reviewer fixture
provider: ollama
model: profile-model
default_prompt: {DEFAULT}
max_turns: 2
skills: {KEY}
tools:
  enabled: [grep]
agents_md: false
''',
    AGENT + 'system.md': SYSTEM,
    BASE + f'skills/{KEY}/SKILL.md': skill(KEY, 'Ledger review checklist'),
    '.skills/ledger/SKILL.md': skill(KEY, 'Project description', 'PROJECT-BODY'),
    BASE + 'skills/secret/SKILL.md': skill('secret', 'Ledger hidden config', 'PRIVATE-A'),
    BASE + 'skills/manual/SKILL.md': skill('manual', 'Ledger hidden manifest', 'PRIVATE-B',
                                         'disable-model-invocation: true\n'),
    BASE + 'skills/blocked/SKILL.md': skill('blocked', 'Ledger tool request', 'PRIVATE-C',
                                          'allowed-tools: []\n'),
    'canary.txt': 'UNREAD-CANARY',
    'AGENTS.md': 'PROJECT-AGENTS-CANARY',
}


def names(request):
    return [t['function']['name'] for t in request.get('tools', [])]


def success(f):
    assert f.finish() == 0, (f.stdout, f.stderr)
    assert len(f.requests) == 1, f.requests
    return f.requests[0]


def catalog(f, *args):
    env = dict(HOME=str(f.root), XDG_CONFIG_HOME=str(f.root / '.config'),
               PATH='/usr/bin:/bin', LC_ALL='C.UTF-8', BLOOD_BASE_URL='not-an-inference-route')
    return subprocess.run([str(Path(sys.argv[1]).resolve()), *args], cwd=f.root, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=6)


def check_profiles():
    with Ask(['--', '@missing', '@reviewer'], question=None, files=FILES, config_suffix=CONFIG) as f:
        r = success(f)
        assert r['model'] == 'preferred-model'
        system, user = r['messages']
        assert system['content'].startswith(SYSTEM + '\n\n<preloaded_skills>')
        assert system['content'].count(SKILL_BODY) == 1
        assert user == {'role': 'user', 'content': DEFAULT}
        # The preference replaces the profile's list; project instructions stay unread.
        # Go registers skill tools independently of the profile's local tools.
        assert set(names(r)) == {'activate_skill', 'grep', 'manage_workspace', 'read_file', 'search_skills'}
        assert 'PROJECT-AGENTS-CANARY' not in json.dumps(r)
        listed = catalog(f, 'agents', '--user')
        assert listed.returncode == 0 and b'reviewer (Display label)' in listed.stdout, listed
        shown = catalog(f, 'agents', 'show', 'reviewer')
        assert shown.returncode == 0 and b'  model: preferred-model' in shown.stdout, shown
        assert b'System prompt:' in shown.stdout and SYSTEM.encode() in shown.stdout, shown
        disabled = catalog(f, 'agents', '--builtin')
        assert disabled.returncode == 0 and b'developer' not in disabled.stdout, disabled
        for invalid in [('agents', '--invalid'), ('agents', 'show', 'Display label')]:
            result = catalog(f, *invalid)
            assert result.returncode == 1 and not result.stdout, result

    with Ask(['-areviewer', '--skills=none', '--system-message=', '-pollama:cli-model',
              '--tools', 'read_file,grep,glob', '@literal', '@'], question='Question',
             files=FILES, config_suffix=CONFIG) as f:
        r = success(f)
        assert r['model'] == 'cli-model' and set(names(r)) == {'read_file', 'grep', 'glob', 'manage_workspace'}, r
        assert r['messages'] == [{'role': 'user', 'content': '@literal @ Question'}], r

    with Ask(['--agent=./.config/term-llm/agents/reviewer', '--skills=none', '-f', 'canary.txt'],
             question=None, stdin='stdin fixture', files=FILES, config_suffix=CONFIG) as f:
        r = success(f)
        assert r['model'] == 'profile-model' and set(names(r)) == {'grep', 'manage_workspace'}, r  # no registry preferences for a path
        wire = r['messages'][-1]['content']
        assert 'stdin fixture' in wire and 'UNREAD-CANARY' in wire and DEFAULT not in wire, wire

    # --tools none wins over the profile: a requested read does not run.
    with Ask(['@reviewer', '--tools', 'none', '--skills=none'], files=FILES, config_suffix=CONFIG,
             turns=[[tool(arguments='{"path":"canary.txt"}')]]) as f:
        assert f.finish() == 1, (f.stdout, f.stderr)
        assert len(f.requests) == 1 and not names(f.requests[0]), f.requests
        assert b'tools are disabled' in f.stderr and (f.root / 'canary.txt').read_text() == 'UNREAD-CANARY'


def check_provider_only():
    with Ask(['@reviewer'], files={AGENT + 'agent.yaml': 'provider: ollama\n'},
             config_suffix='ask: {provider: chatgpt, model: gpt-ask-only}\n') as f:
        r = success(f)
        assert r['model'] == 'fixture', r  # providers.ollama.model in the loopback config


def check_search():
    calls = [[tool('s1', 'search_skills', '{"query":"LEDGER"}')],
             [tool('s2', 'search_skills', '{"query":true}')], ['SEARCH-OK']]
    with Ask(['@reviewer', '--tools=none', '--skills=ledger,+', '--max-turns=3'], turns=calls,
             files=FILES, config_suffix=CONFIG) as f:
        assert f.finish() == 0, (f.stdout, f.stderr)
        first, second, third = f.requests
        assert names(first) == ['activate_skill', 'search_skills']
        schema = first['tools'][1]['function']['parameters']
        assert schema['required'] == ['query'] and list(schema['properties']) == ['query']
        result = second['messages'][-1]
        assert result['role'] == 'tool' and 'Ledger review checklist' in result['content'], result
        for forbidden in ('SKILL-BODY', str(f.root), 'Ledger hidden', 'Ledger tool request'):
            assert forbidden not in result['content'], result
        invalid = next(row for row in third['messages'] if row.get('tool_call_id') == 's2')
        assert json.loads(invalid['content'])['error'] == {
            'type': 'INVALID_PARAMS', 'message': 'failed to parse arguments: json: cannot unmarshal bool '
            'into Go struct field SearchSkillsArgs.query of type string'}
        assert b'SEARCH-OK' in f.stdout

    with Ask(['@reviewer', '--tools=none', '--skills=+'], turns=calls, files=FILES, config_suffix=CONFIG) as f:
        assert f.finish() == 1 and len(f.requests) == 2, (f.stderr, f.requests)
        assert b'turn' in f.stderr.lower(), f.stderr

    for args, suffix in [(['--skills=+'], 'skills: {auto_invoke: false}\n'),
                         (['--tools=none'], CONFIG),
                         (['--skills=none'], CONFIG)]:
        with Ask(args, files=FILES, config_suffix=suffix) as f:
            req = success(f)
            assert names(req) == ([] if '--skills=none' in args else ['activate_skill', 'search_skills']), f.requests
            assert all(marker not in json.dumps(req) for marker in (SKILL_BODY, "PRIVATE-A", "PRIVATE-B"))


def check_refusals():
    # A completion hook is reported and never run.
    with Ask(['--agent=reviewer', '--skills=none'],
             files={**FILES, AGENT + 'agent.yaml': 'on_complete: "touch never-run"\n'}) as f:
        success(f)
        assert b'on_complete' in f.stderr and not (f.root / 'never-run').exists(), f.stderr

    cases = [(['--agent=reviewer'], {'allowed_models: ["ollama:other"]': 'allowed_models'})]
    for args, case in cases:
        extra, diagnostic = next(iter(case.items()))
        manifest = 'name: reviewer\n' + extra + '\n'
        with Ask(args, files={**FILES, AGENT + 'agent.yaml': manifest}) as f:
            assert f.finish() == 1 and not f.requests, (f.stderr, f.requests)
            assert diagnostic.encode() in f.stderr and b'never-run' not in f.stderr, f.stderr

    with Ask(['--agent=reviewer', '--skills=none'], files={**FILES,
             AGENT + 'agent.yaml': 'name: reviewer\nskills: all\n'}) as f:
        # SetupSkills resolves the CLI selector before applying the profile.
        assert not names(success(f))

    # The pinned resolver only expands defined template keys. An unknown
    # expression must not open the file or disclose its contents.
    with Ask(['@reviewer'], files={**FILES, AGENT + 'system.md': '{{ file: never-read }}',
                                  'never-read': 'FILE-INCLUDE-CANARY'}) as f:
        req = success(f)
        assert 'FILE-INCLUDE-CANARY' not in json.dumps(req)

    for args, extra, message in [(['--skills=blocked'], {}, 'allowed-tools'),
                                 (['--resume', '--skills=ledger'], {}, 'fresh ask'),
                                 (['--resume', '@reviewer'], {}, 'fresh ask'),
                                 (['@reviewer'], {AGENT + 'agent.yaml': 'name: [bad\n'}, 'YAML')]:
        with Ask(args, files={**FILES, **extra}) as f:
            assert f.finish() == 1 and not f.requests, (f.stderr, f.requests)
            assert message.encode() in f.stderr and b'never-read' not in f.stderr, f.stderr
            assert os.fsencode(f.root) not in f.stderr

    with Ask(['@reviewer'], files={**FILES, AGENT + 'agent.yaml': 'name: [bad\n',
                                  'secondary/reviewer/agent.yaml': 'name: Fallback\n'}) as f:
        assert f.finish() == 1, f.stderr
        p = f.root / '.config/term-llm/config.yaml'
        result = catalog(f, 'agents', 'show', 'reviewer')
        assert result.returncode == 1 and b'YAML' in result.stderr
        assert p.is_file() and not f.requests


@contextmanager
def trusted_gpt():
    with GPT() as g:
        root = g.root.resolve()
        g.env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / '.config'))
        yield g


def check_responses():
    with trusted_gpt() as g:
        agents = g.root / AGENT
        agents.mkdir(parents=True)
        (agents / 'agent.yaml').write_text('provider: chatgpt\nmodel: gpt-6.2-sol-medium\nmax_turns: 2\n')
        (agents / 'system.md').write_text(SYSTEM)
        docs = g.root / BASE / 'skills/ledger'
        docs.mkdir(parents=True)
        (docs / 'SKILL.md').write_text(skill(KEY, 'Ledger review checklist'))
        item = {'type': 'function_call', 'id': 'fc_search', 'call_id': 'call_search',
                'name': 'search_skills', 'status': 'completed', 'arguments': '{"query":"ledger"}'}
        g.turns = [[
            {'type': 'response.output_text.delta', 'delta': 'INTERMEDIATE-NOT-FINAL'},
            {'type': 'response.output_item.added', 'output_index': 0,
             'item': {**item, 'status': 'in_progress', 'arguments': ''}},
            {'type': 'response.function_call_arguments.delta', 'output_index': 0,
             'item_id': item['id'], 'delta': item['arguments']},
            {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
            {'type': 'response.completed', 'response': {'id': 'resp_search',
                                                       'status': 'completed', 'output': [item]}},
        ], 'RESPONSES-OK']
        result = g.run('ask', '@reviewer', '--skills', 'all', 'Find metadata')
        assert result.returncode == 0 and result.stdout.rstrip().endswith(b'RESPONSES-OK'), result
        first, second = g.requests
        assert [t['name'] for t in first['tools']] == ['activate_skill', 'search_skills'], first
        assert SYSTEM in json.dumps(first) and SKILL_BODY not in json.dumps(first)
        receipt = next(row for row in second['input'] if row.get('call_id') == 'call_search' and
                       row['type'] == 'function_call_output')
        assert receipt['type'] == 'function_call_output' and receipt['call_id'] == 'call_search'
        assert 'Ledger review checklist' in receipt['output'] and SKILL_BODY not in receipt['output']


def check_plain_responses():
    delta = {'type': 'response.output_text.delta', 'delta': 'TENTATIVE-PROFILE-TEXT'}
    failed = {'type': 'response.failed', 'response': {
        'status': 'failed', 'error': {'code': 'server_error', 'message': 'PRIVATE-ERROR-CANARY'}}}
    argv = ('ask', '@reviewer', '--tools=none', '--skills=none', 'Review fixture')
    for events in ([delta, failed], [delta], None):
        with trusted_gpt() as g:
            agent = g.root / AGENT
            agent.mkdir(parents=True)
            (agent / 'agent.yaml').write_text('provider: chatgpt\n')
            if events is None:
                g.raw = (b'event: response.output_text.delta\n'
                         b'data: {"type":"response.output_text.delta","delta":"TENTATIVE-PROFILE-TEXT",')
            else:
                g.turns = [events]
            result = g.run(*argv)
            assert result.returncode == 1 and result.stdout == b'' and result.stderr, result
            for canary in (delta['delta'], 'PRIVATE-ERROR-CANARY', g.token):
                assert canary.encode() not in result.stderr, result
            assert g.gets == 1 and len(g.requests) == 1 and g.requests[0]['stream'] is True

    # Pinned Go plain_text.go buffers until Done, even when no tools are
    # offered. Delayed completion must still commit the text exactly once.
    with trusted_gpt() as g:
        agent = g.root / AGENT
        agent.mkdir(parents=True)
        (agent / 'agent.yaml').write_text('provider: chatgpt\n')
        g.turns = ['PREVIEW-ONCE']
        g.gap = 3.0
        deadline = monotonic() + g.gap
        with subprocess.Popen([g.binary, *argv], cwd=g.root, env=g.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
            early = bytearray()
            try:
                with DefaultSelector() as selector:
                    selector.register(p.stdout, EVENT_READ)
                    while len(early) < len(b'PREVIEW-ONCE'):
                        remaining = deadline - monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            break
                        chunk = os.read(p.stdout.fileno(), 4096)
                        if not chunk:
                            break
                        early.extend(chunk)
                assert not early, early
                rest, stderr = p.communicate(timeout=8)
            finally:
                if p.poll() is None:
                    p.kill()
            assert p.returncode == 0 and rest == b'PREVIEW-ONCE\n\n' and stderr == b'', (p.returncode, rest, stderr)
        assert g.gets == 1 and len(g.requests) == 1 and not g.requests[0].get('tools')


if __name__ == '__main__':
    check_profiles()
    check_provider_only()
    check_search()
    check_refusals()
    check_responses()
    check_plain_responses()
    print('ok: ask prompt and provider defaults, ceilings, preloads, search on both transports, Responses streaming and cutoffs')
