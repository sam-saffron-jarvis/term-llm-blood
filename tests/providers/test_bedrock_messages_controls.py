#!/usr/bin/env python3
"""Standalone delegated Bedrock Messages boundary journeys, using only loopback."""

from collections import deque
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys
from urllib.parse import quote

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import mcall, msg, resp
from test_grok_journey import egress_sink
from test_tagged_controls import document, stream as responses_stream


DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SELECTED = 'bedrock-lab'
DECOY = 'bedrock'
MODEL = 'anthropic.claude-haiku-4-5-20251001-v1:0'
OTHER = 'anthropic.fixture-not-admitted'
SUFFIX = 'model/' + quote(MODEL, safe='') + '/invoke-with-response-stream'
PROMPT = 'Reply to the synthetic scoped boundary check.'
ANSWER = 'The selected Bedrock Messages route completed the turn.'
WRONG = 'An unselected route answered this request.'
PRIVATE = 'synthetic-private-http-diagnostic'


def messages_stream(events):
    data = b''.join(f"event: {row['type']}\ndata: {json.dumps(row)}\n\n".encode() for row in events)
    return 200, 'text/event-stream; charset=utf-8', data, ()


SUCCESS = messages_stream(msg(ANSWER))


class Controls(Fixture):
    def isolate(self, source, sink):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(source, self.cli)
        assert not self.cli.is_symlink() and not self.cli.samefile(source)
        self.only_cli()
        self.config.chmod(0o600)
        self.caller = 'sk-tlp-' + token_hex(32)
        self.mount = '/selected/' + token_hex(8) + '/'
        self.neighbor = '/neighbor/' + token_hex(8) + '/'
        self.invoke = self.mount + SUFFIX
        self.trace = []
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        AWS_EC2_METADATA_DISABLED='true', OPENCODE_CATALOG_BASE_URL=sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = sink

    def only_cli(self):
        assert list(self.cli.parent.iterdir()) == [self.cli]

    def _handler(self):
        fx = self

        class Peer(BaseHTTPRequestHandler):
            timeout = 3

            def log_message(self, *_):
                pass

            def respond(self):
                op = self.command, self.path
                size = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(size) if 0 < size <= 1024 * 1024 else b''
                trusted = (self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer]
                           and not any(key.lower() in ('cookie', 'proxy-authorization', 'x-api-key')
                                       or key.lower().startswith('x-amz-') for key in self.headers))
                fx.trace.append((op, trusted, self.headers.get('Anthropic-Version'), raw))
                if not trusted:
                    reply = document({}, 401)
                elif op == DISCOVERY:
                    reply = fx.discovery
                elif op == ('POST', fx.invoke):
                    # Any unintended retry would succeed, rather than mask itself as the same error.
                    reply = fx.replies.popleft() if fx.replies else SUCCESS
                elif op == ('POST', fx.neighbor + SUFFIX):
                    reply = messages_stream(msg(WRONG))
                elif self.command == 'POST' and self.path in (
                        fx.mount + 'openai/v1/responses', fx.neighbor + 'openai/v1/responses'):
                    reply = responses_stream(resp(WRONG))
                else:
                    reply = document({}, 404)
                status, media, data, headers = reply
                self.send_response(status)
                self.send_header('Content-Type', media)
                if not any(key.lower() == 'content-length' for key, _ in headers):
                    self.send_header('Content-Length', str(len(data)))
                for key, value in headers:
                    self.send_header(key, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(data)
                    except ConnectionError:
                        pass

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = respond

        return Peer

    def ask(self, label, *, local=(MODEL,), remote=(MODEL,), disabled=False, discovery=None,
            discover=True, posts=1, error=None, replies=(), write_tool=False, alias=None, role=None):
        providers = []
        for name, mount, allowed in ((DECOY, self.neighbor, (MODEL,)), (SELECTED, self.mount, remote)):
            providers.append({'id': name, 'family': 'inference',
                              'config': {'type': 'bedrock', 'allowed_models': list(allowed)},
                              'routes': [{'name': name + '-runtime', 'profile': 'bedrock',
                                          'local_prefix': mount, 'websocket': False}]})
        self.discovery = discovery if discovery is not None else document({'revision': 1, 'providers': providers})
        self.replies = deque(replies)
        self.trace.clear()
        self.bearer = self.caller + '.Boundary-1'
        enabled = '    enabled: false\n' if disabled else ''
        mapping = f'    model_map: {json.dumps({alias: MODEL})}\n' if alias else ''
        policy = f'agents:\n  preferences:\n    developer:\n      allowed_models: {json.dumps(role)}\n' if role else ''
        self.config.write_text(f'''default_provider: {SELECTED}
provider_discovery: config
providers:
  {SELECTED}:
    type: bedrock
    model: {MODEL}
    allowed_models: {json.dumps(local)}
{mapping}{enabled}  {DECOY}:
    type: bedrock
    model: {MODEL}
    allowed_models: {json.dumps([MODEL])}
proxy:
  url: {self.provider_url}
  token: {self.caller}
  tag: Boundary-1
  providers: {json.dumps([SELECTED, DECOY])}
{policy}''', encoding='utf-8')
        result = subprocess.run(
            [self.cli, 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
             '--approval', 'prompt', *(['--tools', 'write_file'] if write_tool else []),
             '-p', f'{SELECTED}:{alias or MODEL}', *(['@developer'] if role else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=5,
        )
        output = result.stdout + result.stderr
        assert not any(value in output for value in (self.caller, PRIVATE, WRONG)), (label, 'leaked detail or wrong route')
        assert 'provider sdk adapter' not in output.lower(), (label, 'unexpected SDK fallback', output)
        self.only_cli()
        trace = [op for op, _, _, _ in self.trace]
        expected = ([DISCOVERY] if discover else []) + [('POST', self.invoke)] * posts
        assert trace == expected, (label, 'unexpected network trace', trace, expected, output)
        assert not self.replies, (label, 'a scripted reply was not consumed')
        if error is None:
            lines = result.stdout.strip().splitlines()
            assert result.returncode == 0 and lines and lines[-1] == ANSWER, (label, result)
            if not write_tool:
                assert lines == [ANSWER], (label, result)
        else:
            assert result.returncode != 0 and ANSWER not in output and result.stderr.strip(), (label, result)
            assert error.lower() in output.lower(), (label, result)
        bodies = []
        for op, trusted, version, raw in self.trace:
            assert trusted and self.caller.encode() not in raw, (label, op, 'wrong scoped authentication')
            if op == DISCOVERY:
                assert not raw
                continue
            body = json.loads(raw)
            assert version == '2023-06-01', (label, 'wrong Anthropic-Version header', version)
            assert body['anthropic_version'] == 'bedrock-2023-05-31', (label, body)
            assert not ({'model', 'stream', 'previous_response_id'} & body.keys()), (label, body)
            assert PROMPT in json.dumps(body['messages']), (label, body)
            bodies.append(body)
        return bodies


def terminal_failures(fx):
    hidden = {'error': {'message': PRIVATE + ' ' + fx.caller}}
    fx.ask('failed discovery cannot fall through to an enabled sibling', posts=0,
           discovery=document(hidden, 403), error='')
    for status, headers in ((401, ()), (429, (('Retry-After', '0'),)),
                            (307, (('Location', fx.provider_url + fx.neighbor + SUFFIX),))):
        fx.ask(f'invocation HTTP {status} is terminal', replies=[document(hidden, status, headers)], error=str(status))
    started = messages_stream(msg('not reached')[:1])
    fx.ask('a clean SSE EOF without a message_stop is terminal', replies=[started], error='')
    short = (*started[:3], (('Content-Length', str(len(started[2]) + 7)),))
    fx.ask('short HTTP body is terminal', replies=[short], error='')
    event = {'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'peer overloaded'}}
    fx.ask('an SSE error is terminal even if success follows on the same stream',
           replies=[messages_stream([event, *msg(ANSWER)])], error='')
    for prefix in (b'event: error\ndata: {}\n\n', b'data: [DONE]\n\n'):
        fx.ask('an early terminal marker cannot be superseded',
               replies=[(200, SUCCESS[1], prefix + SUCCESS[2], ())], error='')
    # Insert whole records inside a valid turn. A blank record must not
    # dispatch its event name or affect the following content and stop.
    start, rest = SUCCESS[2].split(b'\n\n', 1)
    assert b'event: message_start' in start and b'event: message_stop' in rest
    for label, record, error in (
        ('empty data', b'data:\n\n', None),
        ('whitespace data', b'data:   \t \r\n\r\n', None),
        ('multiline blank data', b'data: \v\f\ndata: \t\n\n', None),
        ('Unicode whitespace', 'data: \u00a0\u3000\n\n'.encode(), None),
        ('blank named error', b'event: error\ndata: \t\n\n', None),
        ('malformed content', b'event: content_block_delta\ndata:  {bad json}  \n\n', ''),
        ('malformed unnamed data', b'data:  {bad json}  \n\n', ''),
    ):
        payload = start + b'\n\n' + record + rest
        fx.ask(label, replies=[(200, SUCCESS[1], payload, ())], error=error)
    disguised = SUCCESS[2].replace(b'event: message_stop', b'event: ping')
    fx.ask('a ping cannot supply message_stop', replies=[(200, SUCCESS[1], disguised, ())], error='')
    fx.ask('a final complete record at clean EOF is delivered', replies=[(200, SUCCESS[1], SUCCESS[2].rstrip(), ())])
    whole = {'type': 'message', 'content': [{'type': 'text', 'text': ANSWER}], 'stop_reason': 'end_turn'}
    fx.ask('a unary JSON answer is not a stream', replies=[document(whole, 200)], error='')
    fx.ask('a unary snapshot is not a terminal event', replies=[messages_stream([whole])], error='')
    fx.ask('AWS media never retries SSE', replies=[(200, 'application/vnd.amazon.eventstream', SUCCESS[2], ())], error='')
    fx.ask('2xx non-AWS media still carries SSE', replies=[(201, 'application/octet-stream', SUCCESS[2], ())])
    fx.ask('the same scope succeeds with a complete SSE turn')


def admission(fx):
    fx.ask('a disabled named provider cannot use the enabled sibling', disabled=True,
           discover=False, posts=0, error='disabled')
    fx.ask('the sibling grant cannot authorize the selected local model', local=(OTHER,),
           discover=False, posts=0, error='allowed_models')
    fx.ask('the sibling grant cannot authorize the selected remote model', remote=(OTHER,),
           posts=0, error='allowed_models')
    fx.ask('the same named provider succeeds after exact local and remote grants')
    alias = 'lab-haiku'
    both = (alias, MODEL)
    roles = [SELECTED + ':' + item for item in both]
    fx.ask('a mapped selector cannot bypass the local wire ID restriction', alias=alias, local=(alias,),
           remote=both, discover=False, posts=0, error='policy')
    for grant in both:
        fx.ask('both identities must match the exact remote grant', alias=alias, local=both,
               remote=(grant,), posts=0, error='allowed_models')
    fx.ask('built-in role requires the explicit wire ID too', alias=alias, local=both, remote=both,
           role=roles[:1], discover=False, posts=0, error='allowed')
    fx.ask('same mapping after exact local, remote and role grants', alias=alias, local=both,
           remote=both, role=roles)


def approval(fx):
    target = fx.workspace / 'approval-target.txt'
    original = b'Keep this disposable file unchanged.\n'
    target.write_bytes(original)
    before = target.stat()
    args = {'path': target.name, 'content': 'This write has not been approved.\n'}
    ident = 'toolu_' + token_hex(8)
    events = mcall('write_file', args, ident)
    proposal = messages_stream(events)
    (unsolicited,) = fx.ask('a peer cannot enable a tool by calling one', replies=[proposal], error='tools are disabled')
    assert not unsolicited.get('tools')
    fx.ask('a tool block cannot trigger a follow-up without a terminal message_stop',
           write_tool=True, replies=[messages_stream(events[:-1])], error='')
    for missing in ('message_start', 'content_block_stop', 'message_delta'):
        fx.ask('an incomplete tool batch cannot dispatch: ' + missing, write_tool=True, error='',
               replies=[messages_stream([row for row in events if row['type'] != missing])])
    fx.ask('a tool-result invocation failure does not trigger another round or switch routes',
           write_tool=True, posts=2, replies=[proposal, document({}, 503)], error='503')
    assert target.read_bytes() == original
    first, follow = fx.ask('headless write still needs approval and returns one scoped receipt',
                           write_tool=True, posts=2, replies=[proposal])
    assert sum(tool.get('name') == 'write_file' for tool in first['tools']) == 1
    calls = [(message['role'], block) for message in follow['messages']
             if isinstance(message['content'], list) for block in message['content']]
    (call_role, call), = [item for item in calls if item[1].get('type') == 'tool_use']
    (receipt_role, receipt), = [item for item in calls if item[1].get('type') == 'tool_result']
    assert (call_role, receipt_role) == ('assistant', 'user')
    assert call['id'] == receipt['tool_use_id'] == ident
    assert call['name'] == 'write_file' and call['input'] == args
    assert receipt['is_error'] is True and 'interactive approval' in json.dumps(receipt['content']).lower()
    after = target.stat()
    assert target.read_bytes() == original
    assert (after.st_ino, after.st_mtime_ns, after.st_mode) == (before.st_ino, before.st_mtime_ns, before.st_mode)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    if not source.is_absolute() or not source.is_file() or not os.access(source, os.X_OK):
        raise SystemExit('supply an absolute path to an executable')
    with egress_sink() as (sink, attempts), Controls() as fixture:
        fixture.isolate(source.resolve(), sink)
        terminal_failures(fixture)
        admission(fixture)
        approval(fixture)
        assert not attempts, ('unexpected public or external fallback', attempts)
    print('PASS: delegated Bedrock Messages failures stay terminal and model/tool policy stays in force (loopback only)')
