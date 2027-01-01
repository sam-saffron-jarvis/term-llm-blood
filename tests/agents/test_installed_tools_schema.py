#!/usr/bin/env python3
"""Installed JSON custom tool: wire schema, no effects on rejection, exact approval."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


PROFILE = 'fixture-schema'
TOOL = 'fixture_schema'
SCHEMA = {
    'type': 'object',
    'properties': {
        'rows': {'type': 'array', 'minItems': 1, 'maxItems': 2, 'items': {
            'type': 'object', 'additionalProperties': False, 'required': ['tag', 'amount'],
            'properties': {'tag': {'type': 'string', 'minLength': 2, 'maxLength': 2},
                           'amount': {'type': 'integer', 'minimum': 1, 'maximum': 5}},
        }},
        'mode': {'type': 'string', 'enum': ['check', 'record']},
        'sha': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
    },
    'required': ['rows', 'mode'],
    'additionalProperties': False,
}
GOOD = {'rows': [{'tag': '雪杉', 'amount': 3}], 'mode': 'record', 'sha': 'a' * 64}
BAD = (
    ({'mode': 'record'}, 'Missing required profile tool argument'),
    (dict(GOOD, mode='other'), 'Profile tool argument is not in its enum'),
    (dict(GOOD, sha=None), 'Profile tool argument has the wrong type'),
    (dict(GOOD, sha='A' * 64), 'Profile tool argument must be 64 lowercase hexadecimal characters'),
    (dict(GOOD, rows=[]), 'Profile tool argument array length is out of range'),
    (dict(GOOD, rows=[{'tag': 'snow', 'amount': 1}]), 'Profile tool argument string length is out of range'),
    (dict(GOOD, rows=[{'tag': '雪杉', 'amount': 9}]), 'Profile tool argument number is out of range'),
    (dict(GOOD, rows=[{'tag': '雪杉', 'amount': 3, 'extra': True}]), 'Unknown profile tool argument'),
)


def put(path, text, mode=0o600):
    path.write_text(text, encoding='utf-8')
    path.chmod(mode)


@contextmanager
def fixture(binary, schema):
    with TemporaryDirectory(prefix='b4a-schema-', dir=Path(__file__).resolve().parents[2]) as tmp:
        with OfflineChat(binary, Path(tmp), rows=42, cols=180) as peer:
            env = peer.env
            for key in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
                Path(env.setdefault(key, str(peer.home / key.lower()))).mkdir(mode=0o700)
            env.update(TERM_LLM_OFFLINE='1', XDG_CONFIG_DIRS=env['XDG_CONFIG_HOME'],
                       XDG_DATA_DIRS=env['XDG_DATA_HOME'], NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
                env[key] = env[key.lower()] = env['OLLAMA_HOST']
            config = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
            with (config / 'config.yaml').open('a', encoding='utf-8') as out:
                out.write('chat: {approval_mode: prompt}\nskills: {enabled: false}\n')
            agents = config / 'agents'
            bundle = agents / PROFILE
            scripts = bundle / 'scripts'
            for folder in (agents, bundle, scripts):
                folder.mkdir(mode=0o700)
            definition = {'name': TOOL, 'description': 'Record synthetic schema input.',
                          'script': 'scripts/receipt.py', 'call': 'json', 'input': schema}
            put(bundle / 'agent.yaml', f'name: {PROFILE}\nproject_instructions: false\n'
                f'tools:\n  enabled: [read_file]\n  custom: {json.dumps([definition])}\n')
            put(bundle / 'system.md', 'Only inspect the synthetic records.\n')
            put(scripts / 'receipt.py', '''\
#!/usr/bin/python3
from pathlib import Path
import sys

args = sys.stdin.buffer.read()
with (Path.home() / 'fixture-receipt.json').open('xb') as out:
    out.write(args)
print('Synthetic schema receipt')
''', 0o700)
            yield peer


def get_result(request, index):
    item = request['messages'][-1]
    assert item['role'] == 'tool' and item['tool_call_id'] == f'call-{index}', item
    return item['content']


def check_arguments(binary):
    with fixture(binary, SCHEMA) as peer:
        receipt = peer.home / 'fixture-receipt.json'
        split = len(BAD) // 2
        for index, (args, _) in enumerate(BAD):
            if index == split:
                peer.reply('First group of invalid arguments rejected.')
            peer.tool(TOOL, args)
        peer.tool(TOOL, GOOD)
        peer.reply('Synthetic schema validation finished.')
        with peer.launch('@' + PROFILE) as tty:
            tty.expect_idle(timeout=5)
            tty.send(b'/profile on\r')
            tty.expect('Enter or Esc declines', timeout=5)
            tty.send(b'y')
            tty.expect('Installed profile enabled for this chat.', timeout=5)
            tty.expect_idle(timeout=5)
            assert not peer.requests and not receipt.exists()
            tty.send(b'Check the synthetic schema.\r')
            first = peer.wait_request(0, timeout=5)
            definitions = {tool['function']['name']: tool['function'] for tool in first['tools']}
            assert definitions[TOOL]['parameters'] == SCHEMA, definitions
            assert 'scripts/receipt.py' not in json.dumps(first), first
            for index, (_, message) in enumerate(BAD):
                if index == split:
                    tty.expect('First group of invalid arguments rejected.', timeout=5)
                    tty.expect_idle(timeout=5)
                    tty.send(b'Check the remaining synthetic arguments.\r')
                call_index = index + (index >= split)
                result = get_result(peer.wait_request(call_index + 1, timeout=5), call_index)
                assert message in result and not receipt.exists(), (index, result)
            tty.expect(f'Allow {TOOL}?', timeout=5)
            tty.expect('scripts/receipt.py', timeout=5)
            screen = tty.screen()
            # Approval serialization is canonical ASCII, including Unicode.
            assert r'\u96EA\u6749'.lower() in screen.lower() and not receipt.exists(), screen
            tty.send(b'y')
            result = get_result(peer.wait_request(len(BAD) + 2, timeout=5), len(BAD) + 1)
            assert result.strip() == 'Synthetic schema receipt', result
            assert json.loads(receipt.read_bytes()) == GOOD
            tty.expect('Synthetic schema validation finished.', timeout=5)
            tty.expect_idle(timeout=5)
            tty.send(b'/quit\r')


def check_unsupported(binary):
    with fixture(binary, dict(SCHEMA, **{'allOf': []})) as peer:
        peer.reply('Synthetic profile has no tool grant.')
        with peer.launch('@' + PROFILE) as tty:
            tty.expect_idle(timeout=5)
            tty.send(b'/profile on\r')
            tty.expect('Enter or Esc declines', timeout=5)
            tty.send(b'y')
            tty.expect('Invalid installed profile tool grant or unsupported schema', timeout=5)
            tty.expect_idle(timeout=5)
            assert not peer.requests
            tty.send(b'Continue without custom tools.\r')
            assert not peer.wait_request(0, timeout=5).get('tools')
            tty.expect('Synthetic profile has no tool grant.', timeout=5)
            tty.expect_idle(timeout=5)
            tty.send(b'/quit\r')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_installed_tools_schema.py /absolute/path/to/term-llm')
    check_arguments(Path(sys.argv[1]))
    check_unsupported(Path(sys.argv[1]))
    print('OK: installed schema projects intact, rejects invalid values before approval, and approves one exact call')
