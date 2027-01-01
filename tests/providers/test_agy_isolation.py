#!/usr/bin/python3 -I
"""Verify the native direct ACP launch using only an offline synthetic peer."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory


MODEL = 'gemini-4-neon-high'
STRIPPED = ('A35_UNRELATED_CANARY', 'SSH_CLIENT', 'GIT_DIR', 'GIT_WORK_TREE')


def private(path, kind, mode):
    info = path.lstat()
    assert kind(info.st_mode) and stat.S_IMODE(info.st_mode) == mode
    assert info.st_uid == os.geteuid()


def fake_agy():
    if sys.argv[1:] in (['--version'], ['version']):
        print('agy 1.5.25')
        return
    bin_dir = Path(__file__).resolve().parent
    args = sys.argv[1:]
    assert args[0] == 'acp'
    profile = Path(args[args.index('--gemini-dir') + 1])
    cwd = Path.cwd()
    run_root = profile.parent
    (bin_dir / 'started').write_text(json.dumps([str(run_root), os.getpid()]))
    assert args[args.index('--agent') + 1] == 'term-llm'
    assert all(key not in os.environ for key in STRIPPED)
    assert os.environ.get('HOME') == str(bin_dir.parent / 'home')
    assert os.environ.get('PWD') != str(bin_dir.parent / 'caller')
    assert profile == run_root / 'profile' and cwd == run_root / 'neutral'
    for directory in (run_root, cwd, profile, profile / 'config', profile / 'config/agents'):
        private(directory, stat.S_ISDIR, 0o700)
    assert {p.name for p in cwd.iterdir()} == {'.git'}
    git = cwd / '.git'
    assert stat.S_ISDIR(git.lstat().st_mode) and (git / 'objects').is_dir()
    assert (git / 'HEAD').read_text().startswith('ref: refs/heads/')

    agent = profile / 'config/agents/term-llm.md'
    mcp = profile / 'config/mcp_config.json'
    for file in (agent, mcp):
        private(file, stat.S_ISREG, 0o600)
    assert {'name: term-llm', 'mainAgent: true', 'subagent: false', 'tools: []',
            'inheritCustomizations: false'} <= set(agent.read_text().splitlines())
    assert json.loads(mcp.read_text()) == {'mcpServers': {}}
    # Session cleanup must delete this link without touching the caller's files.
    (run_root / 'outside').symlink_to(bin_dir.parent / 'caller', target_is_directory=True)
    (bin_dir / 'checked').touch()

    def send(**body):
        print(json.dumps(dict(jsonrpc='2.0', **body)), flush=True)

    sid = 'synthetic-isolation-session'
    selected = False

    def config(current):
        return [dict(id='model', type='select', currentValue=current,
                     options=[dict(value=value, name=value) for value in ('other', MODEL)])]

    for line in sys.stdin:
        obj = json.loads(line)
        params = obj.get('params', {})
        method = obj['method']
        reply = {}
        if method == 'initialize':
            assert params['protocolVersion'] == 1
            reply = dict(protocolVersion=1, agentCapabilities=dict(loadSession=True,
                         promptCapabilities=dict(image=True), sessionCapabilities=dict(resume={}, close={}),
                         _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
        elif method == 'session/new':
            assert params['cwd'] == str(cwd) and not params.get('mcpServers')
            reply = dict(sessionId=sid, configOptions=config('other'))
        elif method == 'session/set_config_option':
            assert (params['sessionId'], params['configId'], params['value']) == (sid, 'model', MODEL)
            selected = True
            reply = dict(configOptions=config(MODEL))
        elif method == 'session/prompt':
            assert selected and params['sessionId'] == sid
            (bin_dir / 'prompted').touch()
            if (bin_dir / 'fail').exists():
                raise SystemExit(17)
            send(method='session/update', params=dict(sessionId=sid, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text='ISOLATED'))))
            reply = dict(stopReason='end_turn')
        else:
            assert method in ('session/cancel', 'session/close')
        if 'id' in obj:
            send(id=obj['id'], result=reply)


def check(source, fail):
    with TemporaryDirectory(prefix='blood-a35-isolation-') as temp:
        base = Path(temp)
        env = dict(TERM='dumb', LC_ALL='C.UTF-8', NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, directory in (
            ('PATH', 'bin'), ('HOME', 'home'), ('TMPDIR', 'tmp'),
            ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
            ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'), ('XDG_RUNTIME_DIR', 'runtime'),
        ):
            path = base / directory
            path.mkdir(mode=0o700)
            env[key] = str(path)
        bin_dir = base / 'bin'
        caller = base / 'caller'
        caller.mkdir(mode=0o700)
        marker = caller / 'AGENTS.md'
        marker.write_text('Synthetic caller customization\n')
        env.update(A35_UNRELATED_CANARY='synthetic-only', SSH_CLIENT='synthetic-only',
                   GIT_DIR=str(caller / 'redirected-git'), GIT_WORK_TREE=str(caller), PWD=str(caller))
        config = base / 'fixture.yaml'
        config.write_text(f'default_provider: agy-bin\nproviders:\n  agy-bin: {{model: {MODEL}}}\n')
        binary = bin_dir / 'term-llm'
        peer = bin_dir / 'agy'
        shutil.copyfile(source, binary)
        shutil.copyfile(__file__, peer)
        binary.chmod(0o700)
        peer.chmod(0o700)
        if fail:
            (bin_dir / 'fail').touch()
        result = subprocess.run([str(binary), '--config', str(config), '--no-session',
                                 'ask', '--text', '--no-spinner', '--no-search', '--no-web-fetch',
                                 '--tools', 'none', 'Fixture prompt'],
                                cwd=caller, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        assert (bin_dir / 'started').exists(), 'synthetic ACP was not launched'
        assert (bin_dir / 'checked').exists(), 'ACP launch isolation checks failed'
        assert (bin_dir / 'prompted').exists(), 'isolated ACP did not receive a valid prompt'
        run_root, pid = json.loads((bin_dir / 'started').read_text())
        assert not Path(f'/proc/{pid}').exists(), 'ACP peer was not reaped'
        assert not os.path.lexists(run_root), 'private ACP run directory was not removed'
        assert set(caller.iterdir()) == {marker}, 'caller directory changed'
        assert marker.read_text() == 'Synthetic caller customization\n', 'caller customization changed'
        if fail:
            assert result.returncode > 0 and not result.stdout.strip(), 'unexpected failed-turn result'
        else:
            assert result.returncode == 0 and result.stdout.strip() == b'ISOLATED', 'successful turn missing'


if __name__ == '__main__':
    if Path(sys.argv[0]).name == 'agy':
        fake_agy()
    else:
        if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
            raise SystemExit('usage: test_agy_isolation.py /absolute/path/to/term-llm')
        source = Path(sys.argv[1]).resolve(strict=True)
        for fail in (False, True):
            check(source, fail)
        print('OK: native ACP launch isolation, private profile, and cleanup on success and peer failure')
