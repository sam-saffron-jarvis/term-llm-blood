#!/usr/bin/env python3
"""A native foreground gets allow/deny receipts from an SDK-free delegated reviewer."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from chat_driver import _turn_packets


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/openrouter/'
REVIEW = MOUNT + 'chat/completions'
MAIN = '/v1/chat/completions'
PROXY_TOKEN = 'synthetic-fixture-token-1234'
NATIVE_TOKEN = 'synthetic-native-token-1234'
DIRECT_TOKEN = 'synthetic-unused-direct-token-1234'
CALL_ID = 'call_guardrev'
TARGET = 'guardian-result.txt'
CONTENT = 'approved-write'
PROMPT = f'Please write {CONTENT} into {TARGET}.'
FINISHED = 'FOREGROUND-FINISHED'


@contextmanager
def peer(respond):
    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request()

        def handle_request(self):
            body = None
            if self.command == 'POST':
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 1024 * 1024:
                        raise ValueError('invalid body size')
                    body = json.loads(self.rfile.read(size))
                except (ValueError, TimeoutError):
                    self.send_error(400)
                    return
            status, kind, payload = respond(self.command, self.path, self.headers, body)
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join()


def check(binary, outcome):
    trace, reviews, foreground = [], [], []
    lock = threading.Lock()
    discovery = dict(revision=1, providers=[dict(id='openrouter', family='inference', routes=[
        dict(name='openrouter', profile='openrouter', local_prefix=MOUNT, websocket=False),
    ])])
    verdict = json.dumps(dict(outcome=outcome, risk_level='low' if outcome == 'allow' else 'high',
                              user_authorization='high' if outcome == 'allow' else 'unknown',
                              rationale='Fixture-only authorization judgment.'))
    call = dict(calls=[(CALL_ID, 'write_file', dict(path=TARGET, content=CONTENT))])

    def respond(role, token, method, path, headers, body):
        with lock:
            trace.append((role, method, path))
            if headers.get_all('Authorization') != [f'Bearer {token}'] or headers.get('X-Api-Key'):
                return 401, 'application/json', b'{}'
            if role == 'proxy' and (method, path) == ('GET', DISCOVERY):
                return 200, 'application/json', json.dumps(discovery).encode()
            if method != 'POST' or not isinstance(body, dict):
                return 404, 'application/json', b'{}'
            if role == 'proxy' and path == REVIEW and not reviews:
                reviews.append(body)
                turn = [verdict]
            elif role == 'native' and path == MAIN and len(foreground) < 2:
                foreground.append(body)
                turn = call if len(foreground) == 1 else [FINISHED]
            else:
                return 409, 'application/json', b'{}'
            return 200, 'text/event-stream', b''.join(_turn_packets(turn))

    def proxy(*args):
        return respond('proxy', PROXY_TOKEN, *args)

    def native(*args):
        return respond('native', NATIVE_TOKEN, *args)

    with tempfile.TemporaryDirectory(prefix='guardrev-', dir=Path(__file__).resolve().parents[2]) as tmp:
        root = Path(tmp)
        bindir = root / 'bin'
        bindir.mkdir()
        exe = bindir / 'term-llm'
        shutil.copy2(binary, exe)
        # PATH contains only the executable, never a provider SDK or fallback helper.
        env = dict(PATH=str(bindir), HOME=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                   XDG_DATA_HOME=str(root / 'data'), XDG_CACHE_HOME=str(root / 'cache'),
                   LC_ALL='C', TERM_LLM_SKIP_UPDATE_CHECK='1')
        config = root / 'fixture.yaml'
        with peer(proxy) as proxy_url, peer(native) as native_url:
            config.write_text(f'''default_provider: foreground-fixture
providers:
  foreground-fixture:
    type: openai_compatible
    model: foreground-fixture
    base_url: {native_url}/v1
    api_key: {NATIVE_TOKEN}
  openrouter:
    model: guardian-fixture
    base_url: {proxy_url}/blocked-direct
    api_key: {DIRECT_TOKEN}
guardian:
  provider: openrouter
  model: guardian-fixture
  timeout_seconds: 5
proxy:
  url: {proxy_url}
  token: {PROXY_TOKEN}
  providers: [openrouter]
''', encoding='utf-8')
            run = subprocess.run(
                [str(exe), '--config', str(config), 'ask', '--no-session', '--no-search',
                 '--text', '--no-spinner', '--tools', 'write_file', '--approval', 'auto', PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
            )
        for token in (PROXY_TOKEN, NATIVE_TOKEN, DIRECT_TOKEN):
            assert token not in run.stdout + run.stderr, 'fixture credential leaked'
        assert run.returncode == 0 and FINISHED in run.stdout, (outcome, run.returncode, trace)
        assert trace == [('native', 'POST', MAIN), ('proxy', 'GET', DISCOVERY),
                         ('proxy', 'POST', REVIEW), ('native', 'POST', MAIN)], (outcome, trace)
        review, = reviews
        assert review['model'] == 'guardian-fixture' and not review.get('tools')
        review_text = json.dumps(review['messages'])
        assert '>>> APPROVAL REQUEST START' in review_text and PROMPT in review_text
        assert all(req['model'] == 'foreground-fixture' and req.get('tools') for req in foreground)
        follow = foreground[-1]['messages']
        assert '>>> APPROVAL REQUEST START' not in json.dumps(follow)
        receipt, = [msg for msg in follow if msg['role'] == 'tool']
        assert receipt['tool_call_id'] == CALL_ID
        target = root / TARGET
        if outcome == 'allow':
            assert target.read_text(encoding='utf-8') == CONTENT
            assert receipt['content'] == f'Created new file: {target.resolve()} (1 lines).'
        else:
            assert not target.exists()
            assert 'denied' in receipt['content'].lower()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for decision in ('allow', 'deny'):
        check(Path(sys.argv[1]), decision)
    print('OK: SDK-free delegated Guardian allows and denies; native foreground receives both receipts')
