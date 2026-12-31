#!/usr/bin/env python3
"""A51: quoted YAML keys and literal dots do not change CLI path traversal."""

from pathlib import Path
import subprocess
import sys
import tempfile


def check(binary, root):
    home, xdg, tmp = (root / name for name in ('home', 'xdg', 'tmp'))
    for directory in (home, xdg, tmp):
        directory.mkdir(mode=0o700)
    env = {
        'HOME': str(home), 'XDG_CONFIG_HOME': str(xdg), 'TMPDIR': str(tmp),
        'PATH': '/usr/bin:/bin', 'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        'TERM_LLM_OFFLINE': '1',
    }

    def run(config, *args):
        return subprocess.run(
            [str(binary), '--config', str(config), 'config', *args],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=5,
        )

    def expect(config, *args, output):
        result = run(config, *args)
        assert (result.returncode, result.stdout, result.stderr) == (
            0, output.encode('ascii'), b'',
        ), (config.name, args, result)

    def get(config, key, value):
        expect(config, 'get', key, output=f'{value}\n')

    def put(config, key, value):
        expect(config, 'set', key, value, output=f'{key} = {value}\n')

    def seed(name, content):
        config = root / name
        config.touch(mode=0o600)
        config.write_bytes(content)
        return config

    block = b'''"ask.model": 'root-ask-shadow'  # keep
'ask':
  "model": 'ask-old'  # only this scalar changes first
'providers.alpha.model': 'root-alpha-shadow'
"providers":
  'alpha.model': 'providers-alpha-shadow'  # keep
  "alpha":
    'model': 'alpha-old'
  'alpha-2':
    "model": 'alpha-2-old'
'''
    flow = b'''{'ask.model': 'root-ask-shadow', "ask": {'model': 'ask-old'},
 'providers.alpha.model': 'root-alpha-shadow',
 'providers': {"alpha.model": 'providers-alpha-shadow',
               'alpha': {"model": 'alpha-old'}, 'alpha-2': {'model': 'alpha-2-old'}}}
'''
    edits = (
        ('ask.model', 'ask-old', 'ask/new:v1'),
        ('providers.alpha.model', 'alpha-old', '0012'),
        ('providers.alpha-2.model', 'alpha-2-old', 'alpha-2/new:v1'),
    )
    for name, original in (('block.yaml', block), ('flow.yaml', flow)):
        config = seed(name, original)
        expected = original
        for key, old, new in edits:
            get(config, key, old)
            put(config, key, new)
            expected = expected.replace(f"'{old}'".encode('ascii'), f'"{new}"'.encode('ascii'), 1)
            assert config.read_bytes() == expected, (name, key, config.read_bytes())
        for key, _, new in edits:
            get(config, key, new)
        assert config.read_bytes() == expected, name

    # A literal dotted key is not a fallback for a missing nested leaf.
    shadow = b"'chat.model': 'literal-only'  # untouched\n"
    original = shadow + b'"chat": {"max_turns": 12}\n'
    config = seed('missing.yaml', original)
    result = run(config, 'get', 'chat.model')
    assert result.returncode != 0 and result.stdout == b'', result
    assert b'literal-only' not in result.stderr, result
    assert config.read_bytes() == original
    put(config, 'chat.model', 'chat/new:v1')
    get(config, 'chat.model', 'chat/new:v1')
    get(config, 'chat.max_turns', '12')
    assert shadow in config.read_bytes(), config.read_bytes()


if __name__ == '__main__':
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a51-keys-', dir='/tmp') as temp:
        check(binary, Path(temp))
    print('A51 quoted keys and literal dotted siblings passed')
