#!/usr/bin/env python3
"""Prove that the direct Zen launch path retains Guardian and is not a live switch target."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import threading

# Keep the PTY harness usable under python -I without modifying sys.path.
pty_fixture = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'chat' / 'test_model_switch_guardian.py'))
Chat = pty_fixture['Chat']
START = pty_fixture['START']
VERDICT = pty_fixture['VERDICT']
sse = pty_fixture['sse']


MODEL = 'deepseek-v4-flash'
OTHER = 'fixture-reviewer'
CALL_ID = 'call_guard'
ARGS = {'path': 'denied.txt', 'content': 'not authorized'}
PROMPT = 'Exercise the fixture denial. Do not write files.'


def check(source):
    calls = []
    steps = [
        ('zen', MODEL, sse({'tool_calls': [{
            'index': 0, 'id': CALL_ID, 'type': 'function',
            'function': {'name': 'write_file', 'arguments': json.dumps(ARGS)},
        }]}, 'tool_calls')),
        ('other', OTHER, sse({'content': json.dumps(VERDICT)})),
        ('zen', MODEL, sse({'content': 'Zen resumed after denial.'})),
        ('other', OTHER, sse({'content': 'Other route still active.'})),
    ]

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_POST(self):
            index = len(calls)
            n = int(self.headers.get('Content-Length', 0))
            body = json.loads(self.rfile.read(n)) if 0 < n <= 1024 * 1024 else {}
            calls.append(body)
            if index >= len(steps):
                self.send_error(409)
                return
            name, model, packet = steps[index]
            if (self.path != f'/{name}/chat/completions' or body.get('model') != model
                    or self.headers.get_all('Authorization') != [f'Bearer synthetic-{name}']
                    or target.exists()):
                self.send_error(403)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(packet)))
            self.end_headers()
            self.wfile.write(packet)

    with tempfile.TemporaryDirectory(prefix='guard-') as tmp, ExitStack() as stack:
        root = Path(tmp)
        env = dict(TERM='xterm-256color', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key in ('HOME', 'TMPDIR', 'PATH', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                    'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        exe = Path(env['PATH']) / 'term-llm'
        shutil.copy2(source, exe)
        workspace = root / 'work'
        workspace.mkdir(mode=0o700)
        target = workspace / ARGS['path']
        server = stack.enter_context(HTTPServer(('127.0.0.1', 0), Handler))
        origin = f'http://127.0.0.1:{server.server_port}'
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    type: zen
    api_key: synthetic-zen
    base_url: {origin}/zen
    model: {MODEL}
    allowed_models: [{MODEL}]
  other:
    type: openai_compatible
    api_key: synthetic-other
    base_url: {origin}/other
    model: {OTHER}
guardian:
  provider: other
  model: {OTHER}
  timeout_seconds: 5
''', encoding='utf-8')
        config.chmod(0o600)
        argv = [str(exe), 'chat', '--no-session', '--skills', 'none',
                '--tools', 'write_file', '--approval', 'auto']
        chat = stack.enter_context(Chat(argv, env, workspace))
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        chat.expect('Type a message', idle_model=MODEL)
        chat.send(PROMPT)
        chat.expect('Zen resumed after denial.', idle_model=MODEL)
        assert len(calls) == 3 and not target.exists()
        proposal, review, follow_up = calls
        assert any(t['function']['name'] == 'write_file' for t in proposal['tools'])
        assert not review.get('tools') and START in json.dumps(review['messages'])
        assert START not in json.dumps(follow_up['messages'])
        receipt, = [msg for msg in follow_up['messages'] if msg['role'] == 'tool']
        assert receipt['tool_call_id'] == CALL_ID and 'Error [PERMISSION_DENIED]: guardian denied this action:' in receipt['content']
        chat.send(f'/model other:{OTHER}')
        chat.expect(f'Switched model to other:{OTHER}')
        chat.send(f'/model zen:{MODEL}')
        chat.expect('provider has no supported native switch route')
        chat.send('Continue on other route.')
        chat.expect('Other route still active.', idle_model=OTHER)
        chat.quit()
        assert len(calls) == 4 and not target.exists()
        assert list(exe.parent.iterdir()) == [exe]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: Zen received Guardian denial, write absent, direct live rebind refused without changing route')
