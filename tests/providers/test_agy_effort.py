"""Native agy ACP split model/effort selection; no network or SDK fixture.

Run: python3 -B tests/providers/test_agy_effort.py /absolute/path/to/term-llm
"""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


MODEL = 'gemini-4-neon-high'
QUESTION = 'A35 split selection probe'
ANSWER = 'A35-SPLIT-EXACT'
PEER = f'#!/usr/bin/python3 -I\nQUESTION = {QUESTION!r}\nANSWER = {ANSWER!r}\n' + '''
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
mode = (root / 'scenario').read_text()
sid = 'fixture-split-session'
base = 'gemini-4-neon'
model, effort = 'gemini-4-carbon', 'low'


def log(event):
    with (root / 'events').open('a') as handle:
        print(event, file=handle)


def send(**fields):
    print(json.dumps(dict(jsonrpc='2.0', **fields)), flush=True)


def options():
    def option(id, current, choices, category):
        return dict(id=id, name=id, category=category, type='select', currentValue=current,
                    options=[dict(value=value, name=value) for value in choices])

    levels = ['low'] if mode == 'missing-high' else ['low', 'high']
    return [option('model', model, ['gemini-4-carbon', base], 'model'),
            option('thought_level', effort, levels, 'thought_level')]


if sys.argv[1:] in (['--version'], ['version']):
    print('1.5.25')
    sys.exit(0)
if sys.argv[1:4] == ['conversations', 'clean', '-y']:
    sys.exit(0)
assert sys.argv[1] == 'acp'
log('start')
for line in sys.stdin:
    request = json.loads(line)
    assert request['jsonrpc'] == '2.0'
    method = request.get('method')
    params = request.get('params', {})
    if method == 'initialize':
        assert params['protocolVersion'] == 1
        result = dict(protocolVersion=1, agentCapabilities=dict(
            loadSession=True, promptCapabilities=dict(image=True),
            sessionCapabilities=dict(resume={}, close={}),
            _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
    elif method == 'session/new':
        log('new')
        result = dict(sessionId=sid, configOptions=options())
    elif method == 'session/set_config_option':
        key, value = params['configId'], params['value']
        log(f'set {key} {value}')
        assert params['sessionId'] == sid
        if key == 'model':
            assert model != base and value == base
            model = base
        else:
            assert key == 'thought_level' and value == 'high' and model == base and effort == 'low'
            assert mode != 'missing-high'
            if mode != 'wrong-current':
                effort = 'high'
        result = dict(configOptions=options())
    elif method == 'session/prompt':
        log('prompt')
        assert params['sessionId'] == sid and model == base and effort == 'high'
        assert any(part.get('type') == 'text' and QUESTION in part.get('text', '')
                   for part in params['prompt'])
        send(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate='agent_message_chunk', content=dict(type='text', text=ANSWER))))
        result = dict(stopReason='end_turn')
    elif method in ('session/cancel', 'session/close'):
        result = {}
    else:
        log('unexpected method')
        raise AssertionError('unexpected ACP method')
    if 'id' in request:
        send(id=request['id'], result=result)
'''


def check(source, scenario):
    with tempfile.TemporaryDirectory(prefix='blood-a35-effort-') as tmp:
        root = Path(tmp)
        dirs = {name: root / name for name in ('bin', 'home', 'config', 'data', 'cache', 'state', 'tmp')}
        for directory in dirs.values():
            directory.mkdir()
        exe = dirs['bin'] / 'term-llm'
        shutil.copy2(source, exe)
        peer = dirs['bin'] / 'agy'
        peer.write_text(PEER)
        peer.chmod(0o700)
        (dirs['bin'] / 'scenario').write_text(scenario)
        config = root / 'fixture.yaml'
        config.write_text(f'''default_provider: agy-bin
providers:
  agy-bin:
    type: agy-bin
    model: {MODEL}
''')
        env = dict(PATH=str(dirs['bin']), HOME=str(dirs['home']), TMPDIR=str(dirs['tmp']),
                   XDG_CONFIG_HOME=str(dirs['config']), XDG_DATA_HOME=str(dirs['data']),
                   XDG_CACHE_HOME=str(dirs['cache']), XDG_STATE_HOME=str(dirs['state']),
                   LC_ALL='C.UTF-8', TERM='dumb', NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1')
        result = subprocess.run([exe, '--config', config, 'ask', '--tools', 'none', QUESTION],
                                cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=22, check=False)
        log = dirs['bin'] / 'events'
        events = log.read_text().splitlines() if log.exists() else []
        before = ['start', 'new']
        base = 'set model gemini-4-neon'
        exact = before + [base, 'set thought_level high']
        if scenario == 'split':
            assert events == exact + ['prompt'], (scenario, events)
            assert result.returncode == 0 and ANSWER in result.stdout, (scenario, result.returncode)
        else:
            expected = [before, before + [base]] if scenario == 'missing-high' else [exact]
            assert events in expected, (scenario, events)
            assert result.returncode != 0 and ANSWER not in result.stdout, (scenario, result.returncode)


if __name__ == '__main__':
    binary = Path(sys.argv[1])
    assert binary.is_absolute(), 'pass the absolute path to term-llm'
    for case in ('split', 'missing-high', 'wrong-current'):
        check(binary, case)
    print('OK: native agy selects split Neon High exactly before one prompt and rejects inexact selection')
