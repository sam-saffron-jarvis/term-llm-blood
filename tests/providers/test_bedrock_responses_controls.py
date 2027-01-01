#!/usr/bin/env python3
"""Scoped Bedrock Responses must fail closed without retries or tool auto-approval."""

from collections import deque
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture
from opencode_fixture import rcall, resp
from test_grok_journey import egress_sink
from test_tagged_controls import document, stream


DISCOVERY = ('GET', '/_proxy/client/v2/providers')
SUFFIX = 'openai/v1/responses'
MODEL = 'global.openai.gpt-6-luna'
OTHER = 'global.openai.unselected-fixture'
PROMPT = 'Reply to the synthetic Bedrock boundary check.'
ANSWER = 'The scoped Bedrock peer completed the turn.'
DECOY = 'The unselected Bedrock route was reached.'
PRIVATE = 'synthetic-private-provider-detail'
SUCCESS = stream(resp(ANSWER))


class Controls(Fixture):
    def isolate(self, source, sink):
        bindir = self.root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(source, self.cli)
        assert list(bindir.iterdir()) == [self.cli] and not self.cli.is_symlink()
        assert not self.cli.samefile(source)
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1',
                        no_proxy='127.0.0.1', OPENCODE_CATALOG_BASE_URL=sink + '/public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = sink
        self.config.chmod(0o600)
        self.caller = 'sk-tlp-' + token_hex(32)
        self.mount = '/scoped/' + token_hex(8) + '/'
        self.neighbor = '/neighbor/' + token_hex(8) + '/'
        self.bearer = self.caller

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
                           and not any(key in self.headers for key in (
                               'Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Amz-Date',
                               'X-Amz-Security-Token', 'X-Grok-Model-Override')))
                fx.trace.append((op, trusted, raw))
                if not trusted:
                    reply = document({}, 401)
                elif op == DISCOVERY:
                    reply = fx.discovery
                elif op == ('POST', fx.mount + SUFFIX):
                    # If replayed, the peer would succeed; failure alone cannot hide a retry.
                    reply = fx.replies.popleft() if fx.replies else SUCCESS
                elif op == ('POST', fx.neighbor + SUFFIX):
                    reply = stream(resp(DECOY))
                else:
                    reply = document({}, 404)
                status, content_type, data, headers = reply
                self.send_response(status)
                self.send_header('Content-Type', content_type)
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

    def ask(self, label, *, name='bedrock', selector=MODEL, local=None, remote=None, role=None, tools=None,
            disabled=False, tagged=False, replies=(), posts=1, error=None, discovery=None):
        sibling = 'bedrock' if name != 'bedrock' else 'bedrock-neighbor'
        entries = []
        for provider, mount, allowed in ((sibling, self.neighbor, [MODEL]), (name, self.mount, remote)):
            config = {'type': 'bedrock'}
            if allowed is not None:
                config['allowed_models'] = allowed
            entries.append({'id': provider, 'family': 'inference', 'config': config, 'routes': [{
                'name': provider + '-runtime', 'profile': 'bedrock', 'local_prefix': mount,
                'websocket': False,
            }]})
        self.discovery = discovery if discovery is not None else document({'revision': 1, 'providers': entries})
        self.replies = deque(replies)
        self.trace = []
        self.bearer = self.caller + ('.Boundary-1' if tagged else '')
        selected = (f'    allowed_models: {json.dumps(local)}\n' if local is not None else '')
        if disabled:
            selected += '    enabled: false\n'
        config = f'''default_provider: {name}
provider_discovery: config
providers:
  {name}:
    type: bedrock
    model: {MODEL}
{selected}  {sibling}:
    type: bedrock
    model: {MODEL}
    allowed_models: [{MODEL}]
proxy:
  url: {self.provider_url}
  token: {self.caller}
  providers: {json.dumps([name, sibling])}
'''
        if tagged:
            config += '  tag: Boundary-1\n'
        if role is not None:
            config += f'agents:\n  preferences:\n    developer:\n      allowed_models: {json.dumps(role)}\n'
        self.config.write_text(config, encoding='utf-8')
        result = subprocess.run(
            [self.cli, 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
             '--approval', 'prompt', *(['--tools', tools] if tools else []), '-p', f'{name}:{selector}',
             *(['@developer'] if role is not None else []), PROMPT],
            cwd=self.workspace, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding='utf-8', timeout=5,
        )
        output = result.stdout + result.stderr
        assert all(value not in output for value in (self.caller, PRIVATE, DECOY)), (label, 'private data or wrong route')
        assert list(self.cli.parent.iterdir()) == [self.cli]
        expected = [DISCOVERY] + [('POST', self.mount + SUFFIX)] * posts
        trace = [op for op, _, _ in self.trace]
        options = [expected] if posts or discovery is not None or remote is not None else [[]]
        assert trace in options, (label, trace, options, output)
        assert 'provider sdk adapter' not in output.lower(), (label, 'unexpected SDK fallback', output)
        assert not self.replies, (label, 'expected POST never consumed its response')
        if error is None:
            lines = result.stdout.strip().splitlines()
            assert result.returncode == 0 and lines and lines[-1] == ANSWER, (label, result)
            if not tools:
                assert lines == [ANSWER], (label, result)
        else:
            assert result.returncode != 0 and ANSWER not in output and result.stderr.strip(), (label, result)
            assert error.lower() in output.lower(), (label, result)
        bodies = []
        for op, trusted, raw in self.trace:
            assert trusted and self.caller.encode() not in raw, (label, op, 'wrong scoped authentication')
            if op == DISCOVERY:
                assert not raw
                continue
            body = json.loads(raw)
            assert body['model'] == MODEL and body['stream'] is True and body['store'] is False, (label, body)
            assert PROMPT in json.dumps(body['input']) and 'messages' not in body, (label, body)
            assert not body.get('previous_response_id'), (label, body)
            if selector.endswith('-high'):
                assert body['reasoning'] == {'effort': 'high', 'summary': 'auto'}, (label, body)
            bodies.append(body)
        return bodies


def terminal_failures(fx):
    payload = {'error': {'message': PRIVATE + ' ' + fx.caller}}
    fx.ask('failed discovery cannot use any direct, sibling, or previously selected route', posts=0,
           discovery=document(payload, 403), error='')
    for status, headers in ((401, ()), (429, (('Retry-After', '0'),)),
                            (307, (('Location', fx.provider_url + fx.neighbor + SUFFIX),))):
        fx.ask(f'inference HTTP {status} is terminal', tagged=True,
               replies=[document(payload, status, headers)], error=str(status))
    fx.ask('an incomplete SSE response is terminal', tagged=True,
           replies=[stream(resp('unfinished fixture output')[:1], complete=False)], error='')
    fx.ask('the same tagged proxy scope succeeds with a completed response', tagged=True)


def scoped_discovery(fx):
    def row(name, mount, kind='bedrock'):
        return {'id': name, 'family': 'inference', 'config': {'type': kind}, 'routes': [
            {'name': name + '-api', 'profile': 'bedrock', 'local_prefix': mount}]}

    selected = row('bedrock', fx.mount)
    for label, providers in (
            ('missing selected owner', [row('bedrock-neighbor', fx.neighbor)]),
            ('conflicting local and advertised type', [row('bedrock', fx.mount, 'openai')]),
            ('overlapping sibling prefix', [selected, row('bedrock-neighbor', fx.mount + 'openai/')]),
            ('duplicate selected route', [{**selected, 'routes': selected['routes'] + [
                {'name': 'alternate', 'profile': 'bedrock', 'local_prefix': fx.neighbor}]}]),
            ('unsafe discovery mount', [row('bedrock', fx.mount + '../escape/')])):
        fx.ask(label, discovery=document({'revision': 1, 'providers': providers}), posts=0, error='')


def admission(fx):
    fx.ask('a disabled named provider does not use its enabled sibling', name='bedrock-lab',
           disabled=True, posts=0, error='disabled')
    fx.ask('the sibling model grant cannot replace the selected local grant', name='bedrock-lab',
           local=[OTHER], posts=0, error='allowed_models')
    fx.ask('the sibling remote grant cannot replace the selected remote grant', name='bedrock-lab',
           remote=[OTHER], posts=0, error='allowed_models')
    fx.ask('the canonical role grant cannot authorize the named key', name='bedrock-lab',
           role=['bedrock:' + MODEL], posts=0, error='allowed')
    fx.ask('the same named scope succeeds with its exact role and remote grants', name='bedrock-lab',
           role=['bedrock-lab:' + MODEL], remote=[MODEL])


def resolved_model_admission(fx):
    high = MODEL + '-high'
    fx.ask('a literal effort selector cannot grant its full wire ID locally', selector=high,
           local=[high], posts=0, error='policy')
    fx.ask('a literal effort selector cannot grant its full wire ID remotely', selector=high,
           remote=[high], posts=0, error='allowed_models')
    fx.ask('a literal effort selector cannot grant its full wire ID for a role', selector=high,
           role=['bedrock:' + high], posts=0, error='allowed')
    fx.ask('granting both the selector and full wire ID permits the same inference', selector=high,
           local=[high, MODEL], remote=[high, MODEL], role=['bedrock:' + high, 'bedrock:' + MODEL])


def approval(fx):
    target = fx.workspace / 'approval-target.txt'
    original = b'Keep this disposable file unchanged.\n'
    target.write_bytes(original)
    args = {'path': target.name, 'content': 'This proposal was not approved.\n'}
    ident = 'call_' + token_hex(8)
    done, = rcall('write_file', args, ident)
    done['response']['id'] = 'resp_' + ident
    item, = done['response']['output']
    events = [
        {'type': 'response.output_item.added', 'output_index': 0,
         'item': {**item, 'status': 'in_progress', 'arguments': ''}},
        {'type': 'response.function_call_arguments.delta', 'output_index': 0,
         'item_id': item['id'], 'delta': item['arguments']},
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        done,
    ]
    first, follow = fx.ask('a headless write proposal still requires interactive approval', tools='write_file',
                           replies=[stream(events)], posts=2)
    assert sorted(tool['name'] for tool in first['tools']) == ['manage_workspace', 'write_file']
    call, = [item for item in follow['input'] if item.get('type') == 'function_call']
    outcome, = [item for item in follow['input'] if item.get('type') == 'function_call_output']
    assert call['name'] == 'write_file' and call['call_id'] == outcome['call_id'] == ident
    assert json.loads(call['arguments']) == args
    assert 'interactive approval required' in outcome['output'].lower(), outcome
    assert target.read_bytes() == original


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit(f'usage (assertions enabled): {sys.argv[0]} /absolute/path/to/term-llm')
    source = Path(sys.argv[1])
    if not source.is_absolute() or not source.is_file() or not os.access(source, os.X_OK):
        raise SystemExit('supply an absolute path to an executable')
    with egress_sink() as (sink, attempts), Controls() as fixture:
        fixture.isolate(source.resolve(), sink)
        terminal_failures(fixture)
        scoped_discovery(fixture)
        admission(fixture)
        resolved_model_admission(fixture)
        approval(fixture)
        assert not attempts, ('unexpected public or external fallback', attempts)
    print('PASS: scoped Bedrock Responses failures are terminal and model/tool policy stays in force')
