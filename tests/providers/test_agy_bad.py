#!/usr/bin/env python3
"""Direct ACP rejects malformed or mismatched input rather than retrying."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


METHODS = ('initialize', 'session/new', 'session/set_config_option', 'session/prompt')
TEARDOWN = {'session/cancel', 'session/close'}
CASES = {
    'badcaps': 1,
    'wrongid': 1,
    'wrongsid': 4,
    'badjson': 1,
    'unavailable': 2,
    'duplicate': 1,
}


def check(source, mode, steps):
    with tempfile.TemporaryDirectory(prefix='a35-bad-') as temp:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, directory in (
            ('HOME', 'home'), ('PATH', 'bin'), ('TMPDIR', 'tmp'),
            ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
            ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
            ('XDG_RUNTIME_DIR', 'runtime'),
        ):
            path = root / directory
            path.mkdir(mode=0o700)
            env[key] = str(path)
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

    # Allow optional teardown, but not extra handshakes, selections, or prompts.
    expected = list(METHODS[:steps])
    assert events[:steps] == expected, (mode, 'wrong ACP request prefix')
    assert all(method in TEARDOWN for method in events[steps:]), (
        mode, 'unexpected ACP request or retry')
    assert result.returncode > 0, (mode, 'expected a CLI error', result.returncode)
    assert not result.stdout.strip(), (mode, 'published output from failed ACP turn')
    assert result.stderr.strip(), (mode, 'missing error diagnostic')
    assert not any(value in result.stderr for value in
                   (b'FINISHED', b'A35_PRIVATE_FAILURE_CANARY')), (
        mode, 'diagnostic exposed peer-supplied text')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1]).resolve(strict=True)
    for mode, steps in CASES.items():
        check(source, mode, steps)
    print('OK: six invalid ACP exchanges fail closed without retry')
