#!/usr/bin/env python3
"""Exercise both delegated Copilot protocols with a standalone CLI and real reads."""

from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, text_content
from opencode_fixture import resp, rcall


DISCOVERY = '/_proxy/client/v2/providers'
CAP = 1234
ARGS = {'path': 'observation-copilot.txt', 'start_line': 2, 'end_line': 2}


def chat_events(model, call_id, parts):
    def chunk(delta, finish=None):
        return {'id': 'chatcmpl-' + call_id, 'object': 'chat.completion.chunk',
                'model': model, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}

    if parts:
        return [chunk({'role': 'assistant', 'content': parts[0]}),
                *[chunk({'content': part}) for part in parts[1:]], chunk({}, 'stop')]
    args = json.dumps(ARGS)
    split = args.index('copilot') + 1
    return [chunk({'role': 'assistant', 'tool_calls': [{'index': 0, 'id': call_id, 'type': 'function',
             'function': {'name': 'read_file', 'arguments': args[:split]}}]}),
            chunk({'tool_calls': [{'index': 0, 'function': {'arguments': args[split:]}}]}),
            chunk({}, 'tool_calls')]


def responses_events(call_id, parts):
    if parts:
        delta, done = resp(''.join(parts))
        # The answer must come from the deltas, not the terminal envelope.
        done['response']['output'] = []
        return [{**delta, 'delta': part} for part in parts] + [done]
    done, = rcall('read_file', ARGS, call_id)
    done['response']['id'] = 'resp_' + call_id
    item, = done['response']['output']
    args = item['arguments']
    split = args.index('copilot') + 1
    return [
        {'type': 'response.output_item.added', 'output_index': 0,
         'item': {**item, 'status': 'in_progress', 'arguments': ''}},
        *({'type': 'response.function_call_arguments.delta', 'output_index': 0,
           'item_id': item['id'], 'delta': part} for part in (args[:split], args[split:])),
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        done,
    ]


class CopilotJourney(Fixture):
    def __init__(self, source, model, operation):
        super().__init__()
        self.source, self.model, self.operation = source, model, operation
        self.trace, self.bodies = [], []
        self.mount = '/fixture/' + uuid4().hex + '/copilot/'
        self.call_id = 'call_' + uuid4().hex
        self.witness = 'real line two 雪 ' + uuid4().hex
        self.outside_slice = 'unrequested line ' + uuid4().hex
        self.prompt = f'Read only line two of {ARGS["path"]}. Case {uuid4().hex}.'
        self.parts = ('Delegated Copilot ', 'read café successfully: ', uuid4().hex)

    def _setup(self, root):
        super()._setup(root)
        self.note = self.workspace / ARGS['path']
        self.original = f'{self.outside_slice}\n{self.witness}\n'
        self.note.write_text(self.original, encoding='utf-8')
        isolated = root / 'bin'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.only_cli()
        self.env.update(PATH=str(isolated), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.provider_url + '/public')
        self.config.write_text(f'''default_provider: copilot
provider_discovery: config
providers:
  copilot:
    model: {self.model}
    allowed_models: [{self.model}]
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [copilot]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert list(self.binary.parent.iterdir()) == [self.binary], 'SDK sibling must be physically absent'

    def discovery(self):
        return {'revision': 1, 'providers': [{
            'id': 'copilot', 'family': 'inference', 'config': {'allowed_models': [self.model]},
            'routes': [{'name': 'copilot', 'profile': 'copilot', 'local_prefix': self.mount, 'websocket': False}],
        }]}

    def catalog(self):
        vendor = {'id': self.model, 'vendor': 'OpenAI', 'api_backend': 'responses',
                  'model_picker_enabled': True, 'policy': {'state': 'enabled'},
                  'capabilities': {'type': 'chat', 'limits': {'max_output_tokens': CAP, 'max_prompt_tokens': 65536}},
                  'supported_endpoints': ['/' + self.operation]}
        return {'data': [vendor]}

    def check_post(self, body):
        assert body['model'] == self.model and body['stream'] is True
        raw = json.dumps(body, ensure_ascii=False)
        assert self.token not in raw and self.outside_slice not in raw, 'unrelated bytes reached inference'
        followup = len(self.bodies)
        assert followup <= 1, 'unexpected additional POST'
        if not followup:
            assert self.witness not in raw, 'workspace bytes were sent before the tool call'
        if self.operation == 'chat/completions':
            assert 'input' not in body and body['max_tokens'] == CAP
            assert body['stream_options']['include_usage'] is True
            tools = [entry['function'] for entry in body['tools'] if entry['type'] == 'function']
            assert len(tools) == len(body['tools'])
            messages = body['messages']
            if followup:
                assert messages[:-2] == self.bodies[0]['messages'], 'Chat continuation dropped the original request'
                result = receipt(messages, self.call_id, 'read_file', ARGS)
        else:
            assert {'messages', 'previous_response_id'}.isdisjoint(body), 'Responses must remain stateless'
            assert body.get('store') is not True and body['max_output_tokens'] == CAP
            tools = [entry for entry in body['tools'] if entry['type'] == 'function']
            assert len(tools) == len(body['tools'])
            messages = body['input']
            if followup:
                assert messages[:-2] == self.bodies[0]['input'], 'Responses continuation dropped the original request'
                call, output = messages[-2:]
                assert call['type'] == 'function_call' and call['call_id'] == self.call_id
                assert call['name'] == 'read_file' and json.loads(call['arguments']) == ARGS
                assert output['type'] == 'function_call_output' and output['call_id'] == self.call_id
                result = output['output']
        tool, = [spec for spec in tools if spec['name'] == 'read_file']
        assert {spec['name'] for spec in tools}.isdisjoint({'shell', 'write_file', 'edit_file', 'apply_patch'})
        assert tool['parameters']['properties']['path']['type'] == 'string'
        assert [text_content(row) for row in messages if row.get('role') == 'user'] == [self.prompt]
        if followup:
            assert result.rstrip('\n') == '2: ' + self.witness, 'tool result did not contain the actual file slice'
        self.bodies.append(body)

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(3)
                super().setup()

            def log_message(self, *_):
                pass

            def reply(self, chunks, *, kind='application/json', status=200):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(sum(map(len, chunks))))
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()

            def route(self):
                request = self.command, self.path
                fx.trace.append(request)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'wrong proxy auth'
                    assert not any(h in self.headers for h in ('Cookie', 'Proxy-Authorization', 'X-Api-Key'))
                    if request == ('GET', DISCOVERY):
                        self.reply([json.dumps(fx.discovery()).encode()])
                        return
                    if request == ('GET', fx.mount + 'models'):
                        assert 'application/json' in self.headers.get('Accept', '')
                        self.reply([json.dumps(fx.catalog()).encode()])
                        return
                    assert request == ('POST', fx.mount + fx.operation), 'not the registered inference operation'
                    assert 'text/event-stream' in self.headers.get('Accept', '')
                    assert self.headers.get_content_type() == 'application/json'
                    assert self.headers.get('Copilot-Vision-Request') == 'true'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    body = json.loads(self.rfile.read(size))
                    fx.check_post(body)
                    parts = fx.parts if len(fx.bodies) == 2 else ()
                    if fx.operation == 'responses':
                        chunks = [f'event: {row["type"]}\r\ndata: {json.dumps(row, ensure_ascii=False)}\r\n\r\n'.encode()
                                  for row in responses_events(fx.call_id, parts)]
                    else:
                        chunks = [('data: ' + json.dumps(row, ensure_ascii=False) + '\r\n\r\n').encode()
                                  for row in chat_events(fx.model, fx.call_id, parts)]
                    self.reply([*chunks, b'data: [DONE]\r\n\r\n'], kind='text/event-stream')
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    self.reply([b'{"error":"fixture only; no forwarding"}'], status=403)

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Peer

    def argv(self):
        return [str(self.binary), 'ask', '--porcelain', '--no-search', '--no-session', '--approval', 'prompt',
                '--tools', 'read_file', '--max-output-tokens', '4096', '-p', 'copilot:' + self.model, self.prompt]

    def ask(self):
        return subprocess.run(
            self.argv(),
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding='utf-8', timeout=15,
        )


def journey(source, model, operation):
    with CopilotJourney(source, model, operation) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            run = fx.ask()
            hits = drain()
        fx.assert_clean()
        want = [('GET', DISCOVERY), ('GET', fx.mount + 'models'), *[('POST', fx.mount + operation)] * 2]
        assert fx.trace == want, (fx.trace, run.returncode, run.stderr)
        assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (run.stdout, run.stderr)
        assert not any(value in run.stdout + run.stderr for value in (fx.token, fx.witness, fx.outside_slice))
        assert hits and all(mask == 0x20 for mask in hits), 'expected a genuine read with no file write or replacement'
        assert fx.note.read_text(encoding='utf-8') == fx.original
        fx.only_cli()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    journey(Path(sys.argv[1]), 'gpt-4.1', 'chat/completions')
    journey(Path(sys.argv[1]), 'gpt-5.4', 'responses')
    print('PASS: standalone delegated Copilot: both scoped streams and actual read_file replay (loopback only)')
