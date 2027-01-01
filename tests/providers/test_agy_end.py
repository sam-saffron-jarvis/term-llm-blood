#!/usr/bin/env python3
"""Direct ACP EOF, authentication error, and child failure fail without retry."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


METHODS = ('initialize', 'session/new', 'session/set_config_option', 'session/prompt')
TEARDOWN = {'session/cancel', 'session/close'}
CANARY = b'A35_PRIVATE_FAILURE_CANARY'


def check(source, mode, steps):
    with tempfile.TemporaryDirectory(prefix='a35-end-') as temp:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        for name in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME',
                     'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            path = root / name.lower()
            path.mkdir(mode=0o700)
            env[name] = str(path)
        bindir = Path(env['PATH'])
        binary = bindir / 'term-llm'
        shutil.copy2(source, binary)
        peer = bindir / 'agy'
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'support' / 'acp_peer.py', peer)
        peer.chmod(0o700)
        (bindir / 'mode').write_text(mode + '\n', encoding='utf-8')
        config = root / 'config.yaml'
        config.write_text('default_provider: agy-bin\nproviders:\n'
                          '  agy-bin: {model: gemini-4-neon-high}\n', encoding='utf-8')
        env['TERM_LLM_CONFIG'] = str(config)

        result = subprocess.run(
            [str(binary), 'ask', '--tools', 'none', 'Fixture prompt'],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=25,
        )
        log = bindir / 'events'
        assert log.is_file(), (mode, 'ACP peer did not record a request')
        events = log.read_text(encoding='utf-8').splitlines()

    assert tuple(events[:steps]) == METHODS[:steps], (mode, 'wrong ACP request prefix')
    assert all(method in TEARDOWN for method in events[steps:]), (
        mode, 'unexpected ACP request or retry')
    assert result.returncode > 0, (mode, 'expected a CLI error', result.returncode)
    assert not result.stdout.strip(), (mode, 'published output from failed ACP turn')
    diagnostic = result.stderr.lower()
    assert diagnostic.strip(), (mode, 'missing error diagnostic')
    assert CANARY.lower() not in diagnostic, (mode, 'diagnostic exposed peer text')
    if mode == 'auth':
        assert b'authentication required' in diagnostic, 'missing authentication diagnostic'
        assert b'term-llm agy-login' in diagnostic, 'missing authentication recovery guidance'
    else:
        assert b'authentication required' not in diagnostic, (mode, 'misclassified as auth')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    for mode, steps in (('eof', 4), ('auth', 1), ('exiterror', 4)):
        check(source, mode, steps)
    print('OK: three ACP end failures are redacted and not retried; auth includes agy-login guidance')
