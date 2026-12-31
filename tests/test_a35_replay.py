#!/usr/bin/env python3
"""A fresh, tool-less native ACP turn separates appended system and user text."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SYSTEM = 'A35 fixture directive: reply in a complete sentence.'
USER = 'A35 fixture question: which color comes next?'
MODEL = 'gemini-4-neon-high'

PEER = r'''
import json
from pathlib import Path
import sys

if sys.argv[1:] == ['--version']:
    print('agy 1.5.25')
    sys.exit(0)
assert sys.argv[1] == 'acp'
root = Path(__file__).resolve().parent
profile = Path(sys.argv[sys.argv.index('--gemini-dir') + 1])
sid = 'a35-fixture-session'


def send(**message):
    print(json.dumps(dict(jsonrpc='2.0', **message)), flush=True)


def config(current):
    return [dict(id='model', name='Model', category='model', type='select',
                 currentValue=current, options=[dict(value=MODEL, name='Neon High')])]


for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    params = request.get('params', {})
    with (root / 'events').open('a', encoding='utf-8') as events:
        print(method, file=events)
    result = {}
    if method == 'initialize':
        assert type(params['protocolVersion']) is int and params['protocolVersion'] == 1
        result = dict(protocolVersion=1, agentCapabilities=dict(
            loadSession=True, promptCapabilities=dict(image=True),
            sessionCapabilities=dict(resume={}, close={}),
            _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
    elif method == 'session/new':
        assert Path(params['cwd']) == Path.cwd() != Path(WORKSPACE)
        append = params['_meta']['antigravity']['systemPrompt']['append']
        assert append.count(SYSTEM) == 1 and USER not in append
        assert append.count('<workspace>') == append.count('</workspace>') == 1
        explanation = append.split('<workspace>', 1)[1].split('</workspace>', 1)[0]
        assert append.count(WORKSPACE) == 1 and WORKSPACE in explanation
        assert 'real workspace' in explanation and 'isolated' in explanation
        assert 'Active Workspaces' in explanation
        assert params['mcpServers'] == []
        mcp = json.loads((profile / 'config' / 'mcp_config.json').read_text(encoding='utf-8'))
        assert mcp['mcpServers'] == {}
        result = dict(sessionId=sid, configOptions=config('other'))
    elif method == 'session/set_config_option':
        assert params['sessionId'] == sid and params['configId'] == 'model'
        assert params['value'] == MODEL
        result = dict(configOptions=config(MODEL))
    elif method == 'session/prompt':
        assert params['sessionId'] == sid
        blocks = params['prompt']
        assert len(blocks) == 1 and blocks[0]['type'] == 'text' and blocks[0]['text'] == USER + '\n'  # Go promptBuilder.add terminates every text part
        assert all(key not in params for key in ('tools', 'mcpServers'))
        send(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate='agent_message_chunk', content=dict(type='text', text='FINISHED'))))
        result = dict(stopReason='end_turn')
    elif method not in ('session/cancel', 'session/close'):
        raise AssertionError('unexpected request')
    if 'id' in request:
        send(id=request['id'], result=result)
'''


def check(source):
    with tempfile.TemporaryDirectory(prefix='blood-a35-replay-') as name:
        root = Path(name).resolve()
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, dirname in {
            'HOME': 'home', 'PATH': 'bin', 'TMPDIR': 'tmp',
            'XDG_CONFIG_HOME': 'config', 'XDG_CACHE_HOME': 'cache',
            'XDG_DATA_HOME': 'data', 'XDG_STATE_HOME': 'state', 'XDG_RUNTIME_DIR': 'runtime',
        }.items():
            directory = root / dirname
            directory.mkdir(mode=0o700)
            env[key] = str(directory)

        workspace = root / 'project'
        workspace.mkdir()
        bindir = Path(env['PATH'])
        exe = bindir / 'term-llm'
        shutil.copy2(source, exe)
        peer = bindir / 'agy'
        peer.write_text(
            '#!/usr/bin/python3 -I\n'
            f'SYSTEM = {SYSTEM!r}\nUSER = {USER!r}\nMODEL = {MODEL!r}\n'
            f'WORKSPACE = {str(workspace)!r}\n' + PEER, encoding='utf-8',
        )
        peer.chmod(0o700)
        config = root / 'fixture.yaml'
        config.write_text(f'default_provider: agy-bin\nproviders:\n  agy-bin: {{model: {MODEL}}}\n',
                          encoding='utf-8')
        result = subprocess.run(
            [str(exe), '--config', str(config), 'ask', '--no-session', '--text', '--no-spinner',
             '--tools', 'none', '--no-search', '-p', f'agy-bin:{MODEL}', '--system-message', SYSTEM, USER],
            cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=25,
        )
        log = bindir / 'events'
        events = log.read_text(encoding='utf-8').splitlines() if log.is_file() else []
        expected = ['initialize', 'session/new', 'session/set_config_option', 'session/prompt']
        assert events[:4] == expected and all(
            method in ('session/cancel', 'session/close') for method in events[4:]
        ), 'unexpected ACP order, extra request, or retry'
        assert result.returncode == 0, f'ACP replay failed (exit {result.returncode})'
        assert result.stdout.strip() == b'FINISHED', 'wrong visible output'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: tool-less ACP appends system and workspace; sends one plain user prompt')
