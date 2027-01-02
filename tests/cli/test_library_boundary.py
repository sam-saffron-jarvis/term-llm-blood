#!/usr/bin/env python3
"""The public command tree validates the entire invocation before application startup."""

import http.server
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def main(binary):
    requests = []

    class FakeProvider(http.server.BaseHTTPRequestHandler):
        def unexpected(self):
            requests.append((self.command, self.path))
            self.send_error(500)

        do_GET = do_POST = unexpected

        def log_message(self, *_):
            pass

    with tempfile.TemporaryDirectory(prefix='term-llm-cli-boundary-') as temp:
        root = Path(temp)
        env = {'PATH': '/usr/bin:/bin', 'TERM_LLM_SKIP_UPDATE_CHECK': '1'}
        for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME'):
            directory = root / name
            directory.mkdir()
            env[name] = str(directory)
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeProvider) as server:
            serving = threading.Thread(target=server.serve_forever, daemon=True)
            serving.start()
            try:
                env['BLOOD_BASE_URL'] = f'http://127.0.0.1:{server.server_port}/v1'
                cfg = root / 'missing.yaml'
                db = root / 'must-not-open.db'
                target = root / 'must-not-create.txt'
                before = sorted(root.rglob('*'))

                def invoke(*args):
                    return subprocess.run([binary, *map(str, args)], cwd=root, env=env,
                                          stdin=subprocess.DEVNULL, capture_output=True, timeout=10)

                wanted = invoke('ask', '--help')
                assert wanted.returncode == 0 and not wanted.stderr and b'--provider' in wanted.stdout, wanted
                for args in [('ask', '--provider=--help', '-h'), ('-p', 'ollama', 'ask', '-h'),
                             ('--stats', 'help', 'ask')]:
                    result = invoke(*args)
                    assert (result.returncode, result.stdout, result.stderr) == (0, wanted.stdout, b''), result

                cases = [
                    (('ask', '--timeout=invalid', 'question'),
                     b'Error: invalid argument "invalid" for "--timeout" flag: time: invalid duration "invalid"\n'),
                    (('ask', '--provider'), b'Error: flag needs an argument: --provider\n'),
                    (('ask', '--approval=prompt', '--yolo', 'question'),
                     b'Error: if any flags in the group [approval yolo auto] are set none of the others can be; [approval yolo] were all set\n'),
                    (('edit', '--file', target), b'Error: requires at least 1 arg(s), only received 0\n'),
                    (('serve', 'jobs', '--port', server.server_port, '--not-a-flag'),
                     b'Error: unknown flag: --not-a-flag\n'),
                    (('config', 'set', 'exec.suggestions'), b'Error: accepts 2 arg(s), received 1\n'),
                ]
                for args, expected in cases:
                    result = invoke('--config', cfg, '--session-db', db, *args)
                    assert (result.returncode, result.stdout, result.stderr) == (1, b'', expected), result
                    assert sorted(root.rglob('*')) == before, args
                assert requests == [], requests
            finally:
                server.shutdown()
                serving.join()


if __name__ == '__main__':
    main(str(Path(sys.argv[1]).resolve(strict=True)))
