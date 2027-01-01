#!/usr/bin/env python3
"""Real PTY chat: local metadata, explicit activation, tool rounds and scope."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from chat_driver import Chat


BODY = 'ACTIVATION-CANARY first=$ARGUMENTS[0] raw=$ARGUMENTS second=$ARGUMENTS[1]'
INVOKE = '/skills run operator "two words" \'$ARGUMENTS[0]\''
EXPANDED = 'ACTIVATION-CANARY first=two words raw="two words" \'$ARGUMENTS[0]\' second=$ARGUMENTS[0]'


def fixture(home, name, description, body, fields=''):
    path = home / '.skills' / name / 'SKILL.md'
    path.parent.mkdir(parents=True)
    path.write_text(f'---\nname: {name}\ndescription: {description}\n{fields}---\n{body}\n',
                    encoding='utf-8')


def names(request):
    return [entry['function']['name'] for entry in request.get('tools', [])]


def skill_names(request):
    return [name for name in names(request) if name in ('activate_skill', 'search_skills')]


def check_chat():
    with tempfile.TemporaryDirectory(prefix='blood-profile-chat-') as root:
        home = Path(root).resolve()
        agent = home / 'reviewer'
        agent.mkdir()
        (agent / 'agent.yaml').write_text('provider: ollama\nmodel: agent-model\nmax_turns: 1\n'
                                         'tools: {enabled: [grep]}\n', encoding='utf-8')
        (agent / 'system.md').write_text('CHAT PROFILE SYSTEM', encoding='utf-8')
        fixture(home, 'operator', 'Ledger operator metadata', BODY)
        fixture(home, 'primer', 'Unrelated primer metadata', 'PRIMER-INSTRUCTIONS')
        fixture(home, 'private', 'Ledger hidden by config', 'HIDDEN BODY')
        fixture(home, 'locked', 'LEDGER-LOCKED', 'LOCKED BODY',
                'user-invocable: false\ndisable-model-invocation: true\n')
        db = home / 'dialogues.db'
        turns = [dict(calls=[('skill-search', 'search_skills', {'query': 'ledger'})]),
                 ['ACTIVATION-DONE'], ['NEXT-DONE'], ['FRESH-DONE']]
        flags = ('--agent', str(agent), '@ignored', '--tools', 'grep,read_file,spawn_script',
                 '--skills', 'primer,+', '--max-turns', '2', '--session-db', str(db), '--no-spinner')
        with Chat(flags, turns=turns, env={'HOME': str(home)},
                  config_suffix='skills: {never_auto: [private]}\n') as chat:
            chat.send('/skills list\r')
            chat.expect('Ledger operator metadata')
            assert not chat.requests and 'ACTIVATION-CANARY' not in chat.text
            chat.send('q')
            chat.send('/skills show operator\r')
            chat.expect('Description: Ledger operator metadata')
            assert not chat.requests and 'ACTIVATION-CANARY' not in chat.text
            chat.send('q')
            chat.send('/skills run locked\r')
            chat.expect('user activation is not permitted: user-invocable is false')
            chat.send('/skills run operator "unclosed\r')
            chat.expect('unterminated quoted argument')
            chat.send('/code on\r')
            chat.expect('Code Mode cannot be enabled')
            assert not chat.requests

            chat.send(INVOKE + '\r')
            chat.expect('ACTIVATION-DONE')
            chat.expect_idle()
            chat.send('Independent prompt\r')
            chat.expect('NEXT-DONE')
            chat.expect_idle()
            chat.send('/clear\r')
            chat.send('/code on\r')
            chat.expect('Code Mode cannot be enabled')
            chat.send('After clear\r')
            chat.expect('FRESH-DONE')
            chat.expect_idle()
            assert chat.quit() == 0
            assert b'\x1b[?1049l' in chat.raw and 'ACTIVATION-CANARY' not in chat.text
            first, continuation, later, cleared = chat.requests
            for req in chat.requests:
                assert req['model'] == 'agent-model' and set(names(req)) == {
                    'activate_skill', 'grep', 'manage_workspace', 'search_skills'}, req
                assert req['messages'][0]['content'].startswith('CHAT PROFILE SYSTEM\n\n')
                assert 'PRIMER-INSTRUCTIONS' in req['messages'][0]['content']
            assert first['messages'][-1] == {'role': 'user', 'content': INVOKE}, first
            assert first['messages'][0]['content'].count(EXPANDED) == 1
            assert continuation['messages'][0]['content'] == first['messages'][0]['content']
            metadata = next(row for row in continuation['messages'] if row.get('tool_call_id') == 'skill-search')
            assert metadata['role'] == 'tool' and 'Ledger operator metadata' in metadata['content']
            for forbidden in ('ACTIVATION-CANARY', 'Ledger hidden', 'LEDGER-LOCKED', str(home)):
                assert forbidden not in metadata['content'], metadata
            for req in (later, cleared):
                assert not any('ACTIVATION-CANARY' in m.get('content', '') for m in req['messages']), req
            assert any(m.get('content') == INVOKE for m in later['messages'])
            assert not any(m.get('content') == INVOKE for m in cleared['messages'])
            env = dict(PATH='/usr/bin:/bin', HOME=str(home),
                       XDG_CONFIG_HOME=str(chat.root / '.config'), LC_ALL='C.UTF-8')
            saved = subprocess.run([str(Path(sys.argv[1]).resolve()), 'sessions', 'show', '--json', '#1',
                                    '--session-db', str(db)], cwd=chat.root, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
            assert saved.returncode == 0, saved
            assert any(m['text_content'] == INVOKE for m in json.loads(saved.stdout)['messages']), saved
            assert b'ACTIVATION-CANARY' not in saved.stdout and b'PRIMER-INSTRUCTIONS' not in saved.stdout

        with Chat(('-a=' + str(agent), '@removed', '--system-message=', '-pollama:cli-model',
                   '--skills=none', '--tools=none', '--', 'Initial', '@also-removed'),
                  turns=[['OVERRIDE-DONE']], env={'HOME': str(home)}) as chat:
            chat.expect('OVERRIDE-DONE')
            chat.expect_idle()
            assert chat.quit() == 0
            req, = chat.requests
            assert req['model'] == 'cli-model' and not names(req), req
            assert req['messages'] == [{'role': 'user', 'content': 'Initial'}], json.dumps(req)


def check_activation_without_local_tools():
    with tempfile.TemporaryDirectory(prefix='blood-skill-chat-no-tools-') as root:
        home = Path(root).resolve()
        fixture(home, 'operator', 'Ledger operator metadata', BODY)
        turns = [dict(calls=[('skill-search', 'search_skills', {'query': 'ledger'})]),
                 ['ACTIVATION-LOADED'], ['INDEPENDENT-REPLY']]
        with Chat(('--tools', 'none'), turns=turns, env={'HOME': str(home)}) as chat:
            chat.send(INVOKE + '\r')
            chat.expect('ACTIVATION-LOADED')
            chat.expect_idle()
            first, continuation = chat.requests
            assert skill_names(first) == ['activate_skill', 'search_skills'], first
            assert not {'read_file', 'grep', 'shell'} & set(names(first)), first
            assert first['messages'][-1]['content'] == INVOKE, first
            assert first['messages'][0]['content'].count(EXPANDED) == 1, first
            result = next(row for row in continuation['messages'] if row.get('tool_call_id') == 'skill-search')
            assert 'Ledger operator metadata' in result['content']

            chat.send('Independent prompt\r')
            chat.expect('INDEPENDENT-REPLY')
            assert chat.quit() == 0
            _, _, next_request = chat.requests
            assert skill_names(next_request) == ['activate_skill', 'search_skills'], next_request
            assert next_request['messages'][-1]['content'] == 'Independent prompt', next_request
            assert 'ACTIVATION-CANARY' not in json.dumps(next_request), next_request


def check_provider_only():
    with tempfile.TemporaryDirectory(prefix='blood-provider-chat-') as root:
        agent = Path(root).resolve() / 'reviewer'
        agent.mkdir()
        (agent / 'agent.yaml').write_text('provider: ollama\n', encoding='utf-8')
        with Chat(('--agent', str(agent)), turns=[['PROVIDER-DONE']],
                  config_suffix='chat: {provider: chatgpt, model: gpt-chat-only}\n') as chat:
            chat.send('Check the provider model\r')
            chat.expect('PROVIDER-DONE')
            assert chat.quit() == 0
            req, = chat.requests
            assert req['model'] == 'fixture', req  # providers.ollama.model in the loopback config


def check_optional_skill_root():
    with tempfile.TemporaryDirectory(prefix='blood-linked-skill-root-') as root:
        home = Path(root).resolve()
        fixture(home, 'linked', 'LINKED-METADATA-CANARY', 'LINKED-BODY-CANARY')
        linked = home / '.skills'
        target = home / 'target'
        linked.rename(target)
        linked.symlink_to(target, target_is_directory=True)

        with Chat(turns=[['PLAIN-DONE'], ['AFTER-SKILLS-DONE']], env={'HOME': str(home)}) as chat:
            chat.send('Ordinary prompt\r')
            chat.expect('PLAIN-DONE')
            chat.send('/skills list\r')
            chat.expect('cannot scan user skill root')
            assert len(chat.requests) == 1, chat.requests
            chat.send('Still chatting\r')
            chat.expect('AFTER-SKILLS-DONE')
            assert chat.quit() == 0
            first, second = chat.requests
            assert first['messages'][-1]['content'] == 'Ordinary prompt', first
            assert second['messages'][-1]['content'] == 'Still chatting', second
            assert not skill_names(first) and not skill_names(second), chat.requests
            for canary in ('LINKED-METADATA-CANARY', 'LINKED-BODY-CANARY', str(home)):
                assert canary not in chat.text + json.dumps(chat.requests)

            # Explicit preload, discovery and offline listing still fail closed.
            env = dict(PATH='/usr/bin:/bin', HOME=str(home),
                       XDG_CONFIG_HOME=str(chat.root / '.config'), LC_ALL='C.UTF-8')
            binary = str(Path(sys.argv[1]).resolve())
            for args in [('skills',), ('ask', '--skills=linked', 'Preload'),
                         ('ask', '--skills=+', 'Discover')]:
                result = subprocess.run([binary, *args], cwd=chat.root, env=env,
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
                assert result.returncode == 1 and result.stdout == b'', result
                assert b'cannot scan user skill root' in result.stderr, result
                assert str(home).encode() not in result.stderr, result
                assert len(chat.requests) == 2, chat.requests


if __name__ == '__main__':
    check_chat()
    check_activation_without_local_tools()
    check_provider_only()
    check_optional_skill_root()
    print('ok: PTY profile/provider precedence, ephemeral activation, search, disabled tools, and unsafe skill root recovery')
