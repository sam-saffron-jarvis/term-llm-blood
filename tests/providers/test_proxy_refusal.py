"""Run ask through the credential proxy against two loopback Responses fixtures."""

import json
import sqlite3
import subprocess
import sys

from proxy_fixture import Proxy
from test_refusal import PROMPT, WHY, answer, policy


def main(binary):
    p = Proxy(binary)
    operator = p.cfg.read_text().replace('  openai: {label: Local}', '''  openai:
    label: Local
    client:
      model: main
      on_refusal: {cyber: backup, default: backup:other}
      models:
        - id: different
          on_refusal: off
  backup:
    label: Backup
    client: {model: friendly, models: [{id: secondary, alias: friendly}], allowed_models: [secondary, other]}''')
    route = operator[operator.index('  - name: local'):]
    p.cfg.write_text(operator.replace('POST =/chat/completions', 'POST =/responses') + route.replace(
        'name: local', 'name: secondary').replace('provider: openai', 'provider: backup').replace(
        'profile: openai', 'profile: openai-compatible').replace('/local/', '/backup/').replace(
        '/v1', '/target').replace('POST =/chat/completions', 'POST =/chat/completions'))

    reply_mode = "sse"

    def post(handler):
        wire = handler.rfile.read(int(handler.headers['Content-Length']))
        p.seen.append((handler.path, handler.headers.get('Authorization'), json.loads(wire)))
        if handler.path == '/v1/responses':
            if reply_mode == "http":
                status, mime, payload = 403, 'application/json', json.dumps(
                    {'error': {'code': 'cyber_policy', 'message': WHY}}).encode()
            else:
                status, mime, payload = policy(message=WHY)
        else:
            status, mime, payload = 200, 'text/event-stream', (
                b'data: {"id":"fixture","choices":[{"index":0,"delta":{"content":"handled by the target"},"finish_reason":"stop"}]}\n\n'
                b'data: [DONE]\n\n')
        handler.send_response(status)
        handler.send_header('Content-Type', mime)
        handler.send_header('Content-Length', str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)

    p.up.RequestHandlerClass.do_POST = post
    with p:
        allowed = p.issue('allowed', ['openai', 'backup'])['token']
        denied = p.issue('denied', ['openai'])['token']
        cfg = p.root / 'client.yaml'

        def ask(token, source='', target='', direct='', *flags):
            p.seen.clear()
            cfg.write_text(f'''default_provider: openai
proxy:
  url: {p.url}
  token: {token}
{direct}providers:
  openai:
    model: main
{source}{target}''')
            cfg.chmod(0o600)
            return subprocess.run([p.bin, '--config', cfg, 'ask', '--text', '--no-spinner', *flags, PROMPT],
                                  cwd=p.root, env=p.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=15)

        for reply_mode in ('sse', 'http'):
            proc = ask(allowed, '', '', '', '--no-session')
            assert proc.returncode == 0 and proc.stdout.strip() == b'handled by the target', (proc, p.seen)
            assert 'openai:main refused this request (cyber) → backup:friendly'.encode() in proc.stderr, proc
            assert [req[0] for req in p.seen] == ['/v1/responses', '/target/chat/completions'], p.seen
            assert all(req[1] == 'Bearer ' + p.key for req in p.seen), p.seen
            assert p.seen[1][2]['model'] == 'secondary' and PROMPT in json.dumps(p.seen[1][2]), p.seen
        reply_mode = 'sse'

        for token, local, backup, direct in (
            (denied, '', '', ''),
            (allowed, '    on_refusal: {policy: backup}\n', '', ''),
            (allowed, '    on_refusal: off\n', '', ''),
            (allowed, '    models: [{id: main, on_refusal: off}]\n', '', ''),
            (allowed, '', '  backup: {enabled: false}\n', ''),
            (allowed, '', f'  backup: {{base_url: http://127.0.0.1:{p.up.server_port}/direct, api_key: local-fixture}}\n', '  direct: [backup]\n'),
            (allowed, '', '  backup: {allowed_models: [other]}\n', ''),
        ):
            proc = ask(token, local, backup, direct, '--no-session')
            assert proc.returncode != 0 and WHY.encode() in proc.stderr and b'\xe2\x86\x92' not in proc.stderr, (proc, p.seen)
            assert [req[0] for req in p.seen] == ['/v1/responses'], p.seen

        # Construction failure must not retire the source or record a switch.
        db = p.root / 'sessions.db'
        proc = ask(allowed, '', '  backup: {type: openai_compatible, service_tier: priority}\n', '', '--session-db', str(db))
        assert proc.returncode != 0 and b'refusal handover failed:' in proc.stderr and WHY.encode() in proc.stderr, proc
        assert [req[0] for req in p.seen] == ['/v1/responses'], p.seen
        if db.exists():
            with sqlite3.connect(db) as store:
                tables = store.execute("select name from sqlite_master where type='table' and name='sessions'").fetchall()
                if tables:
                    assert all(row[0] == 'openai' for row in store.execute('select provider from sessions'))


def chatgpt_exchange(binary, source, target):
    """ChatGPT negotiates on its separate Responses discovery connection."""
    p = Proxy(binary)
    cfg = p.root / 'client.yaml'
    cfg.write_text(f"""default_provider: {source}
providers:
  {source}: {{model: gpt-6.2-sol-medium}}
proxy:
  url: http://127.0.0.1:{p.up.server_port}
  token: {p.key}
""")
    cfg.chmod(0o600)

    def send(handler, status, mime, body):
        handler.send_response(status)
        handler.send_header('Content-Type', mime)
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def get(handler):
        p.seen.append((handler.path, handler.headers.get('Authorization'), handler.headers.get('X-Term-LLM-Proxy-Capabilities')))
        catalog = {'providers': [
            {'id': 'chatgpt', 'family': 'inference', 'routes': [
                {'name': 'chatgpt', 'profile': 'chatgpt', 'local_prefix': '/chatgpt/'}],
                },
            {'id': 'openai', 'family': 'inference', 'routes': [
                {'name': 'openai', 'profile': 'openai', 'local_prefix': '/openai/'}]},
        ]}
        for row in catalog['providers']:
            if row['id'] == source:
                row['config'] = {'on_refusal': {'default': f'{target}:alternate'}}
        send(handler, 200, 'application/json', json.dumps(catalog).encode())

    def post(handler):
        req = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
        p.seen.append((handler.path, handler.headers.get('Authorization'), req))
        send(handler, *(policy() if handler.path == f'/{source}/responses' else answer()))

    p.up.RequestHandlerClass.do_GET = get
    p.up.RequestHandlerClass.do_POST = post
    try:
        proc = subprocess.run([p.bin, '--config', cfg, 'ask', '--text', '--no-spinner', '--no-session', PROMPT],
                              cwd=p.root, env=p.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=15)
        assert proc.returncode == 0 and proc.stdout.strip() == b'handled by the target', (proc, p.seen)
        assert [call[0] for call in p.seen] == ['/_proxy/client/v2/providers', f'/{source}/responses', f'/{target}/responses'], p.seen
        assert 'on-refusal' in p.seen[0][2].split(', ')
        assert {call[1] for call in p.seen} == {'Bearer ' + p.key}
    finally:
        p.__exit__()


if __name__ == '__main__':
    main(sys.argv[1])
    chatgpt_exchange(sys.argv[1], "chatgpt", "openai")
    chatgpt_exchange(sys.argv[1], "openai", "chatgpt")
