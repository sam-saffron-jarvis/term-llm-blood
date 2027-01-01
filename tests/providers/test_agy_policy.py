#!/usr/bin/env python3
"""Reject forbidden agy-bin configuration before even probing the executable."""

from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile


MODEL = 'gemini-4-neon-high'
CANARY = 'synthetic-a35-policy-value'
PEER = Path(__file__).resolve().parents[1] / 'support' / 'acp_peer.py'
HANDSHAKE = ['initialize', 'session/new', 'session/set_config_option', 'session/prompt']
TEARDOWN = {'session/cancel', 'session/close'}


def config(fields='', *, provider='agy-bin', extra=''):
    return (f'default_provider: {provider}\nproviders:\n'
            f'  {provider}: {{model: {MODEL}{fields}}}\n{extra}')


def invalid_cases(origin):
    # Match restrictions in the pinned AGY route preflight and snapshot check.
    for field, value in {
        'type': 'ollama',
        'enabled': 'false',
        'enable_hooks': 'true',
        'use_websocket': 'true',
        'env': f'{{FIXTURE: {CANARY}}}',
        'ENV': f'{{TERM_LLM_AGY_PROXY_ROOT: "{origin}/{CANARY}"}}',
        'headers': f'{{X-Fixture: {CANARY}}}',
        'api_key': CANARY,
        'credentials': 'api_key',
        'base_url': f'"{origin}/{CANARY}"',
        'url': f'"{origin}/{CANARY}"',
        'proxy': f'{{url: "{origin}/{CANARY}", token: {CANARY}}}',
        'allowed_models': '[fixture-other-model]',
        'env.FIXTURE': CANARY,
    }.items():
        yield field, config(f', {field}: {value}'), 'agy-bin'
    for field in ('access_key_id', 'secret_access_key', 'session_token', 'profile',
                  'region', 'management_key', 'app_url', 'app_title'):
        yield field, config(f', {field}: {CANARY}'), 'agy-bin'
    yield 'dotted provider', config(extra='providers.agy-bin.enable_hooks: true\n'), 'agy-bin'
    yield 'dotted proxy', config(extra=f'proxy.url: "{origin}/{CANARY}"\n'), 'agy-bin'
    yield 'case-folding duplicate', config(', enabled: true, ENABLED: false'), 'agy-bin'
    yield 'alias', config(', type: agy-bin', provider='team-agy'), 'team-agy'
    yield 'unconfigured', 'provider_discovery: config\n', 'agy-bin'
    yield 'effort only', config(), 'agy-bin:high'


def check(binary, root, case, snapshot, selector, origin, allowed=False):
    root.mkdir(mode=0o700)
    settings = root / 'fixture.yaml'
    settings.write_text(snapshot, encoding='utf-8')
    settings.chmod(0o600)
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
               TERM_LLM_CONFIG=str(settings), TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key, directory in (
        ('HOME', 'home'), ('PATH', 'bin'), ('TMPDIR', 'tmp'),
        ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
        ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
        ('XDG_RUNTIME_DIR', 'runtime'),
    ):
        path = root / directory
        path.mkdir(mode=0o700)
        env[key] = str(path)
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env[name] = env[name.lower()] = origin
    env['OLLAMA_HOST'] = origin

    peer = Path(env['PATH']) / 'agy'
    shutil.copyfile(PEER, peer)
    peer.chmod(0o700)
    result = subprocess.run(
        [str(binary), 'ask', '-p', selector, '--tools', 'none', 'Fixture prompt'],
        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
    )
    launches = peer.with_name('launches')
    events = peer.with_name('events')
    assert CANARY.encode() not in result.stdout + result.stderr, (case, 'unredacted output')
    if allowed:
        assert result.returncode == 0 and b'FINISHED' in result.stdout, (case, result.returncode)
        assert launches.is_file(), (case, 'missing peer launch marker')
        methods = events.read_text(encoding='utf-8').splitlines()
        assert methods[:len(HANDSHAKE)] == HANDSHAKE, (case, 'missing exact ACP handshake')
        assert all(method in TEARDOWN for method in methods[len(HANDSHAKE):]), (
            case, 'unexpected ACP request after completion')
    else:
        assert not launches.exists() and not events.exists(), (case, 'agy was launched')
        assert result.returncode > 0, (case, 'expected a CLI error', result.returncode)
        assert b'FINISHED' not in result.stdout and result.stderr.strip(), (case, 'missing denial')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a35-policy-') as temp, socket.socket() as sink:
        # Hold the loopback port without listening: even an attempted request
        # cannot connect to an existing service.
        sink.bind(('127.0.0.1', 0))
        origin = f'http://127.0.0.1:{sink.getsockname()[1]}'
        root = Path(temp)
        binary = root / 'term-llm'
        shutil.copy2(source, binary)
        check(binary, root / 'control', 'control', config(), 'agy-bin', origin, allowed=True)
        defaults = config(', safe: false, enable_hooks: false, use_websocket: false, env: {}, headers: {}')
        check(binary, root / 'defaults', 'safe defaults', defaults, 'agy-bin', origin, allowed=True)
        for i, (case, snapshot, selector) in enumerate(invalid_cases(origin)):
            check(binary, root / str(i), case, snapshot, selector, origin)
    print('OK: agy-bin control works; forbidden configuration never launches agy')
