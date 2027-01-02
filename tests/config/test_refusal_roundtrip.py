"""Keep local provider/model handover rules through the command-line config tools."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


RULE = 'providers.primary.on_refusal'


def main(binary):
    with tempfile.TemporaryDirectory(prefix='refusal-config-') as temp:
        root = Path(temp)
        cfg = root / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir()
        cfg.write_text('''default_provider: primary
providers:
  primary:
    type: openai
    model: main
    api_key: synthetic-private-key
    on_refusal:
      cyber: backup
      default: off # keep this comment
    models:
      - plain
      - id: main
        alias: main-alias
        on_refusal: false
  backup: {type: openai, model: target}
''')
        cfg.chmod(0o600)
        env = {'HOME': temp, 'XDG_CONFIG_HOME': temp, 'XDG_DATA_HOME': temp, 'PATH': '/usr/bin:/bin',
               'TERM_LLM_SKIP_UPDATE_CHECK': '1', 'TERM_LLM_OFFLINE': '1'}

        def run(*args, path=cfg):
            return subprocess.run([binary, '--config', path, *args], cwd=root, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8)

        result = run('config', 'set', RULE + '.policy', 'backup:next:tag')
        assert result.returncode == 0 and result.stdout == RULE + '.policy = backup:next:tag\n', result
        assert run('config', 'get', RULE + '.policy').stdout == 'backup:next:tag\n'
        assert 'default: off # keep this comment' in cfg.read_text() and 'on_refusal: false' in cfg.read_text()
        before = cfg.read_bytes()
        rejected = run('config', 'set', RULE + '.invalid_category', 'backup')
        assert rejected.returncode != 0 and cfg.read_bytes() == before, rejected
        result = run('config', 'set', 'providers.backup.on_refusal', 'false')
        assert result.returncode == 0 and run('config', 'get', 'providers.backup.on_refusal').stdout == 'false\n', result

        shown = run('config', 'show')
        assert shown.returncode == 0 and 'synthetic-private-key' not in shown.stdout, shown
        assert 'on_refusal:' in shown.stdout and 'backup:next:tag' in shown.stdout and 'main-alias' in shown.stdout and 'plain' in shown.stdout, shown
        projected = root / 'projected.yaml'
        projected.write_text(shown.stdout)
        projected.chmod(0o600)
        health = run('doctor', '--only', 'config', '--skip-deferred', '--json', path=projected)
        assert health.returncode == 0, health
        json.loads(health.stdout)
        assert run('config', 'get', RULE + '.policy', path=projected).stdout == 'backup:next:tag\n'
        assert run('config', 'get', 'providers.backup.on_refusal', path=projected).stdout == 'off\n'


if __name__ == '__main__':
    main(sys.argv[1])
