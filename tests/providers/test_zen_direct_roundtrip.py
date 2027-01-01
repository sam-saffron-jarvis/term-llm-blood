#!/usr/bin/env python3
"""Direct Zen ask over local wire, with only the copied CLI and synthetic data."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading


BASE = '/fixture/nested/zen'
CHAT = BASE + '/chat/completions'
KEY = 'synthetic-zen-roundtrip-key'
MODEL = 'deepseek-v4-flash'
PROMPT = 'Reply with the fixture marker.'
PLAIN_REPLY = 'Direct Zen fixture reply.'
READ_PROMPT = 'Read only line two of note.txt.'
CALL_ID = 'zen-read'
ARGS = {'path': 'note.txt', 'start_line': 2, 'end_line': 2}
ARGUMENTS = json.dumps(ARGS, separators=(',', ':'))


def stream(model, deltas, finish):
    for delta, reason in [(delta, None) for delta in deltas] + [({}, finish)]:
        event = {'id': 'chatcmpl-fixture', 'object': 'chat.completion.chunk',
                 'model': model, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': reason}]}
        yield f'data: {json.dumps(event)}\n\n'.encode()
    yield b'data: [DONE]\n\n'


def answer(model, text):
    split = len(text) // 2
    return stream(model, [{'role': 'assistant', 'content': text[:split]},
                          {'content': text[split:]}], 'stop')


def read_call():
    split = len(ARGUMENTS) // 2
    return stream(MODEL, [
        {'role': 'assistant', 'tool_calls': [{
            'index': 0, 'id': CALL_ID, 'type': 'function',
            'function': {'name': 'read_file', 'arguments': ARGUMENTS[:split]},
        }]},
        {'tool_calls': [{'index': 0, 'function': {'arguments': ARGUMENTS[split:]}}]},
    ], 'tool_calls')


def check(source):
    traffic = []
    posts = []
    turns = []
    # Not in the prompt, any tool-call arguments, or any local config.
    line = f'Observed "café": {secrets.token_hex(16)}'
    extra_line = 'Should not return: ' + secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def reply(self, status, parts, content_type='application/json'):
            parts = tuple(parts)
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(sum(map(len, parts))))
            self.end_headers()
            for part in parts:
                self.wfile.write(part)
                self.wfile.flush()

        def reject(self):
            # Also a non-forwarding sink for inadvertent external proxy traffic.
            traffic.append((self.command, self.path))
            self.reply(403, (b'{}',))

        do_GET = do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_OPTIONS = do_PATCH = reject

        def do_POST(self):
            traffic.append((self.command, self.path))
            if (self.path != CHAT or self.headers.get_all('Authorization') != [f'Bearer {KEY}']
                    or self.headers.get_content_type() != 'application/json'):
                self.reply(403, (b'{}',))
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 1 << 20:
                    raise ValueError('invalid request size')
                raw = self.rfile.read(length)
                if KEY.encode() in raw:
                    raise ValueError('key in request body')
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError('invalid request body')
            except (ValueError, TimeoutError):
                self.reply(400, (b'{}',))
                return
            posts.append(body)
            if not turns:
                self.reply(409, (b'{}',))
                return
            turn = turns.pop(0)
            if callable(turn):
                turn = turn(body)
            if turn is None:
                self.reply(422, (b'{"error":"missing or incorrect read result"}',))
                return
            self.reply(200, turn, 'text/event-stream')

    with tempfile.TemporaryDirectory(prefix='zen-') as tmp, \
            ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        root = Path(tmp)
        origin = f'http://127.0.0.1:{server.server_port}'
        env = dict(TERM='dumb', LC_ALL='C.UTF-8', NO_COLOR='1', TERM_LLM_SKIP_UPDATE_CHECK='1',
                   NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                    'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR'):
            directory = root / key.lower()
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = origin
        binary = Path(env['PATH']) / 'term-llm'
        shutil.copy2(source, binary)  # Physically copy only the CLI into an empty private directory.
        workspace = root / 'work'
        workspace.mkdir(mode=0o700)
        (workspace / ARGS['path']).write_text(f'{extra_line}\n{line}\n{extra_line}\n', encoding='utf-8')
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600)
        config.write_text(f'''default_provider: zen
provider_discovery: config
providers:
  zen:
    api_key: {KEY}
    base_url: {origin}{BASE}/
    model: {MODEL}
    allowed_models: [{MODEL}, big-pickle]
''', encoding='utf-8')

        def run(selector, model, prompt, scripts, *, tools='none', final=None):
            traffic.clear()
            posts.clear()
            turns[:] = scripts
            result = subprocess.run(
                [binary, 'ask', '--porcelain', '--no-spinner', '--no-search', '--no-session',
                 '--approval', 'prompt', '--tools', tools, '-p', f'zen:{selector}', prompt],
                cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding='utf-8', timeout=12,
            )
            assert KEY not in result.stdout + result.stderr, 'key in CLI output'
            if final is not None:
                assert result.returncode == 0, (selector, result.returncode, result.stderr, traffic)
                assert result.stdout == final + '\n\n', result.stdout
            else:
                assert result.returncode != 0, 'unsolicited tool call succeeded'
                assert 'tools are disabled' in (result.stdout + result.stderr).lower()
                assert line not in result.stdout + result.stderr
            assert traffic == [('POST', CHAT)] * len(scripts), traffic
            assert len(posts) == len(scripts) and not turns, 'fixture did not send every expected turn'
            for body in posts:
                assert body['model'] == model and body['stream'] is True and 'input' not in body
                offered = body.get('tools') or []
                if tools == 'read_file':
                    assert all(tool['type'] == 'function' for tool in offered)
                    by_name = {tool['function']['name']: tool for tool in offered}
                    assert len(offered) == 2 and set(by_name) == {'manage_workspace', 'read_file'}
                    tool = by_name['read_file']
                    schema = tool['function']['parameters']
                    assert schema['type'] == 'object' and schema['properties']['path']['type'] == 'string'
                else:
                    assert not offered, 'tools advertised for a tool-free ask'
            initial = posts[0]['messages']
            assert [m for m in initial if m['role'] == 'user'] == [{'role': 'user', 'content': prompt}]
            assert all(m['role'] in ('system', 'user') for m in initial), initial
            assert line not in json.dumps(initial, ensure_ascii=False), 'file bytes sent before the approved read'
            assert extra_line not in json.dumps(posts, ensure_ascii=False), 'out-of-range lines reached provider'

        worker = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
        worker.start()
        try:
            run(MODEL, MODEL, PROMPT, [answer(MODEL, PLAIN_REPLY)], final=PLAIN_REPLY)
            run('big_pickle', 'big-pickle', PROMPT, [answer('big-pickle', PLAIN_REPLY)], final=PLAIN_REPLY)
            # A fixture can emit a tool call even against --tools none. The CLI
            # must neither execute it nor send a follow-up with file contents.
            run(MODEL, MODEL, PROMPT, [read_call()])
            read_receipt = {'role': 'tool', 'tool_call_id': CALL_ID, 'content': f'2: {line}'}

            def finish_read(body):
                # Send the final answer only if the CLI actually supplied the read bytes.
                messages = body.get('messages')
                receipt = messages[-1] if isinstance(messages, list) and messages else None
                if receipt == read_receipt:
                    return answer(MODEL, 'Line two was ' + receipt['content'][3:] + '.')
                return None

            run(MODEL, MODEL, READ_PROMPT, [read_call(), finish_read],
                tools='read_file', final=f'Line two was {line}.')
            first, followup = posts
            assert followup['messages'][:-2] == first['messages'], 'original prompt changed on follow-up'
            assistant, receipt = followup['messages'][-2:]
            assert assistant['role'] == 'assistant'
            assert assistant['tool_calls'] == [{
                'id': CALL_ID, 'type': 'function', 'function': {'name': 'read_file', 'arguments': ARGUMENTS},
            }]
            assert receipt == read_receipt, receipt
        finally:
            server.shutdown()
            worker.join(timeout=3)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: standalone direct Zen streamed plain and alias asks, rejected an unsolicited read, and replayed the exact approved read result')
