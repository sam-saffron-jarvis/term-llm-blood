#!/usr/bin/env python3
"""Standalone ask drives the isolated native agy-bin ACP peer, without the SDK."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


MODEL = 'gemini-4-neon-high'
TURN = ['initialize', 'session/new', 'session/set_config_option', 'session/prompt']
TEARDOWN = {'session/cancel', 'session/close'}
THOUGHT_CANARY = b'A35_PRIVATE_THOUGHT_CANARY'
PEER = Path(__file__).resolve().parents[1] / 'support' / 'acp_peer.py'


def check(source, mode):
    with tempfile.TemporaryDirectory(prefix=f'blood-a35-{mode}-') as temp:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, name in (('HOME', 'home'), ('PATH', 'bin'), ('TMPDIR', 'tmp'),
                          ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
                          ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                          ('XDG_RUNTIME_DIR', 'runtime')):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        env.update(dict.fromkeys(('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
                                  'http_proxy', 'https_proxy', 'all_proxy'),
                                 'http://127.0.0.1:1'))

        bin_dir = Path(env['PATH'])
        cli = bin_dir / 'term-llm'
        for original, target in ((source, cli), (PEER, bin_dir / 'agy')):
            shutil.copyfile(original, target)
            target.chmod(0o700)
        (bin_dir / 'mode').write_text(mode + '\n', encoding='utf-8')
        config = root / 'config.yaml'
        config.write_text(f'default_provider: agy-bin\nproviders:\n'
                          f'  agy-bin: {{model: {MODEL}}}\n', encoding='utf-8')
        env['TERM_LLM_CONFIG'] = str(config)

        result = subprocess.run(
            [str(cli), '--no-session', 'ask', '--text', '--no-spinner', '--no-search',
             '--no-web-fetch', '--tools', 'none', 'Finish the synthetic turn.'],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        log = bin_dir / 'events'
        assert log.is_file(), (mode, 'ACP peer was not reached', result.returncode)
        events = log.read_text(encoding='utf-8').splitlines()
        # The peer checks the exact model config value before accepting the prompt.
        assert events[:len(TURN)] == TURN, (mode, 'out-of-order or missing ACP request')
        assert all(method in TEARDOWN for method in events[len(TURN):]), (
            mode, 'unexpected ACP request or retry after prompt')
        assert result.returncode == 0, (mode, 'ask failed', result.returncode)
        assert THOUGHT_CANARY not in result.stdout and THOUGHT_CANARY not in result.stderr, (
            mode, 'thought chunk leaked to ask output')
        assert result.stdout.strip() == b'FINISHED', (mode, 'incorrect visible answer')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {Path(sys.argv[0]).name} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for case in ('ok', 'split', 'thought'):
        check(binary, case)
    print('OK: standalone direct ACP selects exact model and renders only the visible answer')
