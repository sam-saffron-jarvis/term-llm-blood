#!/usr/bin/env python3
"""Exercise authorized Grok Responses and an allowed read in a copied CLI, offline."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp


DISCOVERY = '/_proxy/client/v2/providers'
MODEL = 'grok-4.6'
SYSTEM = 'Synthetic Grok fixture instructions.'
ARGS = {'path': 'sample.txt', 'start_line': 2, 'end_line': 2}


def reasoning(call_id):
    return {'type': 'reasoning', 'id': 'rs_' + call_id,
            'encrypted_content': 'opaque_' + call_id, 'summary': []}


def read_events(call_id):
    terminal, = rcall('read_file', ARGS, call_id)
    terminal['response']['id'] = 'resp_read_' + call_id
    item, = terminal['response']['output']
    terminal['response']['output'].insert(0, reasoning(call_id))
    args = item['arguments']
    split = args.index('sample') + 2
    return [
        {'type': 'response.output_item.done', 'output_index': 0, 'item': reasoning(call_id)},
        {'type': 'response.output_item.added', 'output_index': 1,
         'item': {**item, 'status': 'in_progress', 'arguments': ''}},
        *({'type': 'response.function_call_arguments.delta', 'output_index': 1,
           'item_id': item['id'], 'delta': delta} for delta in (args[:split], args[split:])),
        {'type': 'response.output_item.done', 'output_index': 1, 'item': item},
        terminal,
    ]


def answer_events(parts):
    delta, terminal = resp(''.join(parts))
    return [{**delta, 'delta': part} for part in parts] + [terminal]


class FixtureHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, status, mime, chunks):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(sum(map(len, chunks))))
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(chunk)
            self.wfile.flush()

    def doc(self, status, data):
        self.reply(status, 'application/json', [json.dumps(data).encode()])

    def deny(self):
        self.doc(403, {'error': 'fixture only, no forwarding'})


@contextmanager
def egress_sink():
    attempts = []

    class Sink(FixtureHandler):
        def blocked(self):
            attempts.append((self.command, self.path))
            self.deny()

        do_CONNECT = do_GET = do_HEAD = do_POST = do_PUT = blocked

    with ThreadingHTTPServer(('127.0.0.1', 0), Sink) as listener:
        runner = threading.Thread(target=listener.serve_forever, args=(0.025,), daemon=True)
        runner.start()
        try:
            yield f'http://127.0.0.1:{listener.server_port}', attempts
        finally:
            listener.shutdown()
            runner.join(timeout=3)


class GrokJourney(Fixture):
    """Use the web agent fixture's short private /tmp tree with an exact Grok route binding."""

    expected_tools = ['manage_workspace', 'read_file']

    def _setup(self, root):
        self.request_ids = set()
        self.mount = f'/custom/{uuid4().hex}/grok/'
        self.trace = []
        self.bodies = []
        super()._setup(root)

    def configure(self, source, sink, *, tool):
        self.tool = tool
        self.call_id = 'call_read_' + uuid4().hex
        self.inactive_line = 'other fixture line ' + uuid4().hex
        self.witness = 'line two 雪 ' + uuid4().hex
        self.parts = ('Scoped Grok streamed ', 'a café response ', uuid4().hex)
        self.prompt = ('Use read_file for line two of sample.txt. ' if tool else 'Answer without a tool. ')
        self.prompt += 'Synthetic request ' + uuid4().hex
        isolated = self.root / 'bin'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(source)
        self.only_cli()
        self.env.update(PATH=str(isolated), NO_COLOR='1', OPENCODE_CATALOG_BASE_URL=sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = sink
        self.config.write_text(f'''default_provider: grok
provider_discovery: config
providers:
  grok:
    model: {MODEL}
    allowed_models: [{MODEL}]
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [grok]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    def receipt(self, body):
        previous, call, output = body['input'][-3:]
        assert previous == reasoning(self.call_id)
        assert call['id'] == 'fc_' + self.call_id and call['status'] == 'completed'
        assert call['type'] == 'function_call' and call['call_id'] == self.call_id
        assert call['name'] == 'read_file' and json.loads(call['arguments']) == ARGS
        assert output == {'type': 'function_call_output', 'call_id': self.call_id,
                          'output': '2: ' + self.witness}, 'tool receipt did not contain the actual file slice'
        assert body['input'][:-3] == self.bodies[0]['input'], 'continuation lost the original prompt'

    def validate_post(self, headers, body, index):
        assert headers.get('X-Grok-Model-Override') == MODEL, 'missing Grok model override'
        assert 'text/event-stream' in headers.get('Accept', '')
        assert headers.get_content_type() == 'application/json'
        assert body['model'] == MODEL and body['stream'] is True and body['store'] is False
        assert body['max_output_tokens'] == 64000
        session = body['prompt_cache_key']
        assert session and headers.get('X-Grok-Session-Id') == headers.get('X-Grok-Conv-Id') == session
        if index:
            assert self.bodies[0]['prompt_cache_key'] == session
        rid = UUID(headers['X-Grok-Req-Id'])
        assert rid.version == 4 and rid not in self.request_ids
        self.request_ids.add(rid)
        assert SYSTEM in body['instructions']
        assert body['text']['verbosity'] == 'low'
        assert 'reasoning.encrypted_content' in body['include']
        assert {'messages', 'previous_response_id'}.isdisjoint(body)
        assert all(row.get('role') not in {'system', 'developer'} for row in body['input'])
        assert [row['content'] for row in body['input'] if row.get('role') == 'user'] == [self.prompt]
        raw = json.dumps(body, ensure_ascii=False)
        assert self.token not in raw and self.inactive_line not in raw
        tools = body.get('tools') or []
        if self.tool:
            assert sorted(t['name'] for t in tools) == self.expected_tools
            tool, = [t for t in tools if t['name'] == 'read_file']
            assert tool['type'] == 'function' and tool['name'] == 'read_file'
            assert tool['parameters']['properties']['path']['type'] == 'string'
            assert body['tool_choice'] == 'auto' and body['parallel_tool_calls'] is True
        else:
            assert not tools
        if index:
            assert self.tool and index == 1, 'unexpected extra inference request'
            self.receipt(body)
        else:
            assert self.witness not in raw, 'file value was already on the wire before the tool ran'

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                fx.trace.append((self.command, self.path))
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'wrong proxy auth'
                    assert not any(name in self.headers for name in ('Cookie', 'Proxy-Authorization', 'X-Api-Key'))
                    if (self.command, self.path) == ('GET', DISCOVERY):
                        self.doc(200, {'revision': 1, 'providers': [{
                            'id': 'grok', 'family': 'inference', 'config': {'allowed_models': [MODEL]},
                            'routes': [{'name': 'grok', 'profile': 'grok', 'local_prefix': fx.mount,
                                        'websocket': False}],
                        }]})
                        return
                    assert (self.command, self.path) == ('POST', fx.mount + 'responses'), 'not the bound Responses route'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    index = len(fx.bodies)
                    fx.validate_post(self.headers, body, index)
                    fx.bodies.append(body)
                    rows = read_events(fx.call_id) if fx.tool and not index else answer_events(fx.parts)
                    chunks = [f'event: {row["type"]}\r\ndata: {json.dumps(row, ensure_ascii=False)}\r\n\r\n'.encode()
                              for row in rows]
                    self.reply(200, 'text/event-stream', [*chunks, b'data: [DONE]\r\n\r\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Peer

    def argv(self):
        tools = ['--tools', 'read_file'] if self.tool else []
        return [str(self.binary), 'ask', '--porcelain', '--no-session', '--no-search',
                '--approval', 'prompt', '--system-message', SYSTEM, '--max-output-tokens', '100000',
                *tools, '-p', f'grok:{MODEL}', self.prompt]

    def ask(self):
        return subprocess.run(
            self.argv(),
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding='utf-8', timeout=12,
        )


def journey(binary, *, tool):
    with egress_sink() as (sink, blocked), GrokJourney() as fx:
        fx.configure(binary, sink, tool=tool)
        note = fx.workspace / ARGS['path']
        original = f'{fx.inactive_line}\n{fx.witness}\n'
        note.write_text(original, encoding='utf-8')
        with watch_effect(note, opens=True) as drain:
            run = fx.ask()
            hits = drain()
        fx.assert_clean()
        assert not blocked, ('unexpected egress or public catalog access', blocked)
        expected_posts = 2 if tool else 1
        assert fx.trace == [('GET', DISCOVERY), *[('POST', fx.mount + 'responses')] * expected_posts], (
            fx.trace, run.returncode, run.stderr)
        assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (run.stdout, run.stderr)
        assert not any(value in run.stdout + run.stderr for value in (fx.token, fx.witness, fx.inactive_line, 'opaque_' + fx.call_id))
        if tool:
            assert hits and all(mask == 0x20 for mask in hits), 'expected a genuine file open and no write'
        else:
            assert not hits, 'plain request unexpectedly opened or wrote the file'
        assert note.read_text(encoding='utf-8') == original
        fx.only_cli()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    journey(binary, tool=False)
    journey(binary, tool=True)
    print('PASS: standalone scoped Grok Responses, one authorized read and stateless continuation (loopback only)')
