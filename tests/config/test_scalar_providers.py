#!/usr/bin/env python3
"""A51: typed provider edits survive a fresh, offline catalog load."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


FIXTURE = '''# Keep the provider catalog comment.
default_provider: home_fixture  # keep the selector comment
providers:
  home_fixture: {type: openai_compatible, model: 'home/original:v1'}
  lab_2-test: {type: openai_compatible, model: 'lab/original:v1'}  # keep the lab comment
'''


def run(binary, work, env, *args):
    result = subprocess.run(
        [str(binary), *args], cwd=work, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding='utf-8', timeout=5,
    )
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert result.stderr == '', (args, result.stderr)
    return result.stdout


def catalog_models(cli):
    # Stale mode reads the configured provider index without model discovery.
    # Omit --provider so this also verifies the persisted default selector.
    return [row['id'] for row in json.loads(cli('models', '--stale', '--json'))]


def check(binary):
    with tempfile.TemporaryDirectory(prefix='a51-providers-', dir='/tmp') as temp:
        work = Path(temp)
        env = {
            'PATH': '/usr/bin:/bin', 'TERM_LLM_SKIP_UPDATE_CHECK': '1',
            'TERM_LLM_OFFLINE': '1',
        }
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
            directory = work / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        directory = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
        directory.mkdir(mode=0o700)
        config = directory / 'config.yaml'
        config.touch(mode=0o600)
        config.write_text(FIXTURE, encoding='utf-8')

        def cli(*args):
            return run(binary, work, env, *args)

        model_key = 'providers.lab_2-test.model'
        assert catalog_models(cli) == ['home/original:v1']
        assert cli('config', 'get', 'default_provider') == 'home_fixture\n'
        assert cli('config', 'get', model_key) == 'lab/original:v1\n'
        assert cli('config', 'set', 'default_provider', 'lab_2-test') == 'default_provider = lab_2-test\n'
        assert cli('config', 'get', 'default_provider') == 'lab_2-test\n'
        assert catalog_models(cli) == ['lab/original:v1']

        assert cli('config', 'set', model_key, '0012') == f'{model_key} = 0012\n'
        assert cli('config', 'get', model_key) == '0012\n'
        assert catalog_models(cli) == ['0012']

        stored = config.read_text(encoding='utf-8')
        assert 'default_provider: "lab_2-test"' in stored
        assert 'model: "0012"' in stored
        for preserved in ('# Keep the provider catalog comment.', '# keep the selector comment',
                          "home_fixture: {type: openai_compatible, model: 'home/original:v1'}",
                          '# keep the lab comment'):
            assert preserved in stored, preserved


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve(strict=True))
    print('A51 provider edits and offline consumer reload passed')
