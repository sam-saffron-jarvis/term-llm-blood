#!/usr/bin/env python3
"""Offline delegated profile differential: named_scoped_parity.py ABS_BINARY go|previous|current.

Every run isolates HOME/XDG and physically copies only the executable. Pinned
Go is a positive comparator, not a runtime dependency. Loopback fixtures test
real wire requests and streamed results, not live account or service support.
"""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from uuid import uuid4

sys.dont_write_bytecode = True
from scoped_parity import check_public, public_origin
from scoped_effort_parity import SDK_ERROR
from named_direct_parity import clone
from chat_session_fixture import Terminal
from opencode_fixture import answer, resp
from test_grok_journey import FixtureHandler, egress_sink


FAMILY = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-delegated-token'
PROMPT = 'Check the selected delegated OpenCode Go model.'
PARTS = ('Named delegated ', 'profile loopback verified.')
REPLY = ''.join(PARTS)
ALT_MODEL = 'catalog-alternative-44'


@dataclass(frozen=True)
class Profile:
    key: str
    mount: str
    model: str
    wire: str
    effort: str = ''
    other: tuple = ()

    @property
    def selector(self):
        return self.model + ('-' + self.effort if self.effort else '')

    @property
    def models(self):
        return (self.model, *self.other)

    @property
    def allowed(self):
        return (*self.models, self.selector) if self.effort else self.models

    @property
    def pin(self):
        return f'{self.key}:{self.selector}'

    @property
    def path(self):
        return self.mount + '/' + self.wire


def profiles():
    return (
        Profile('opencodelab', '/fixture/team-a', 'future-fixture-44', 'chat/completions',
                other=(ALT_MODEL,)),
        Profile('oc-lab-' + uuid4().hex[:12], '/fixture/team-b',
                'catalog-responses-44', 'responses', effort='high'),
    )


def discovery_row(item):
    return {'id': item.key, 'family': 'inference', 'routes': [{
        'name': item.key, 'profile': FAMILY, 'local_prefix': item.mount + '/',
        'websocket': False,
    }]}


def metadata(items):
    rows = {}
    for item in items:
        for model in item.models:
            npm = '@ai-sdk/openai' if item.wire == 'responses' else '@ai-sdk/openai-compatible'
            rows[model] = {'id': model, 'provider': {'npm': npm}, 'limit': {'output': 4096},
                           'reasoning_options': [{'type': 'effort', 'values': ['low', 'high']}]}
    # No mirrored row for either custom key. Metadata is family-scoped but
    # availability and policy are not.
    return {FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': rows}}


def sse(item):
    if item.wire == 'responses':
        delta, terminal = resp(REPLY)
        events = [{**delta, 'delta': part} for part in PARTS] + [terminal]
    else:
        first, stop = answer(PARTS[0])
        second, _ = answer(PARTS[1])
        second['choices'][0]['delta'].pop('role')
        events = [first, second, stop]
    return [f'data: {json.dumps(event)}\n\n'.encode() for event in events] + [b'data: [DONE]\n\n']


def check_post(item, headers, body):
    assert headers.get('Content-Type', '').split(';')[0] == 'application/json'
    assert isinstance(body, dict) and TOKEN not in json.dumps(body)
    assert body['model'] == item.model and body['stream'] is True, 'streamed wire model'
    assert not body.get('tools'), 'unexpected tool offer'
    responses = item.wire == 'responses'
    user, = [msg for msg in body['input' if responses else 'messages'] if msg['role'] == 'user']
    content = user['content']
    if isinstance(content, list):
        assert all(part['type'] in ('text', 'input_text') for part in content)
        content = ''.join(part['text'] for part in content)
    assert content == PROMPT, 'prompt'
    fields = {'reasoning_effort', 'reasoning', 'thinking', 'generationConfig', 'output_config'}
    reasoning = {key: body[key] for key in fields & body.keys()}
    if responses:
        assert reasoning == {'reasoning': {'effort': item.effort, 'summary': 'auto'}}, reasoning
        assert body.get('store') is False and 'previous_response_id' not in body
    else:
        assert reasoning == {}, reasoning


@contextmanager
def scoped_peer(items, selected, seen, errors):
    canonical = Profile(FAMILY, '/fixture/canonical-trap', 'canonical-only-44', 'chat/completions')
    catalog = {'revision': 11, 'providers': [discovery_row(item) for item in (canonical, *items)]}

    class Handler(FixtureHandler):
        def route(self):
            call = self.command, self.path
            seen.append(call)
            try:
                assert self.headers.get_all('Authorization') == [f'Bearer {TOKEN}'], 'scoped auth'
                if call == ('GET', DISCOVERY):
                    assert not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding')
                    self.doc(200, catalog)
                    return
                assert self.headers.get('X-OpenCode-Client') == 'term-llm', 'scoped client'
                assert self.headers.get('X-OpenCode-Session', '').strip(), 'scoped session'
                if call == ('GET', selected.mount + '/models'):
                    assert not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding')
                    self.doc(200, {'data': [{'id': model} for model in selected.models]})
                elif call == ('POST', selected.path):
                    length = int(self.headers['Content-Length'])
                    assert 0 < length <= 65536, 'bounded fixture request'
                    check_post(selected, self.headers, json.loads(self.rfile.read(length)))
                    self.reply(200, 'text/event-stream', sse(selected))
                else:
                    raise AssertionError('unexpected scoped route')
            except (AssertionError, KeyError, TypeError, ValueError) as exc:
                errors.append((call, str(exc)))
                self.doc(422, {'error': 'fixture request did not match'})

        do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=2)
            assert not thread.is_alive()


@contextmanager
def fixture(binary, items, selected, gap=''):
    seen, errors = [], []
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            scoped_peer(items, selected, seen, errors) as url, \
            public_origin(metadata(items)) as (mirror, public), \
            egress_sink() as (sink, blocked):
        cli, env, config, work = clone(Path(directory), binary, sink)
        env['OPENCODE_CATALOG_BASE_URL'] = mirror
        token = TOKEN
        if gap == 'HTTP file-token reference':
            secret = config.parent / 'synthetic-token'
            secret.write_text(TOKEN + '\n', encoding='utf-8')
            secret.chmod(0o600)
            token = secret.as_uri()
        text = f'default_provider: {items[0].key}\nprovider_discovery: config\nproviders:\n'
        for item in items:
            # [] disables delegation. With an explicit custom base this
            # legitimately takes the previous build's direct path (covered separately).
            base = '' if gap == 'empty selection without a custom base' else (
                f'    base_url: "{url}/direct-trap/{item.key}"\n')
            text += f'''  {item.key}:
    type: {FAMILY}
    model: {item.model}
{base}    api_key: "synthetic-local-trap-{item.key}"
    allowed_models: {json.dumps(item.allowed)}
'''
            if gap == 'structured model mapping' and item == selected:
                text += f'    models: [{{id: {item.model}, alias: mapped}}]\n'
        scope = {
            'canonical selection only': f'providers: [{FAMILY}]',
            'other alias only': f'providers: [{items[0].key}]',
            'empty selection without a custom base': 'providers: []',
            'direct alias': f'direct: [{selected.key}]',
            'direct profile': f'direct: [{FAMILY}]',
        }.get(gap, 'providers: ' + json.dumps([item.key for item in items]))
        text += f'''  {FAMILY}:
    type: {FAMILY}
    model: canonical-only-44
    base_url: "{url}/direct-trap/{FAMILY}"
    api_key: synthetic-local-trap-canonical
    allowed_models: [canonical-only-44]
proxy:
  url: "{url}"
  token: "{token}"
  {scope}
'''
        config.write_text(text, encoding='utf-8')
        config.chmod(0o600)
        yield cli, env, work, seen, public
        assert not blocked, 'external fallback attempted'
        assert not errors, errors
        assert list(cli.parent.iterdir()) == [cli], 'SDK sibling must remain absent'


def check_success(selected, seen, public):
    assert seen == [('GET', DISCOVERY), ('GET', selected.mount + '/models'),
                    ('POST', selected.path)], seen
    check_public(public, TOKEN)
    assert PROMPT not in str(public[0][2])
    assert 'synthetic-local-trap-' not in str(public[0][2])


def drive(binary, mode, items, selected, gap=''):
    with fixture(binary, items, selected, gap) as (cli, env, work, seen, public):
        result = subprocess.run(
            [str(cli), 'ask', '--text', '--no-session', '--skills', 'none', '--no-search',
             '--approval', 'prompt', '-p', selected.pin, PROMPT],
            cwd=work, env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=8,
        )
        assert TOKEN not in result.stdout + result.stderr, 'fixture token leaked to output'
        if mode == 'previous' or gap:
            assert result.returncode == 1 and not result.stdout, result
            assert json.loads(result.stderr) == SDK_ERROR, result.stderr
            assert not seen and not public, (seen, public)
            print(f'OK {mode} {gap or selected.wire}: required SDK before fixture HTTP')
        else:
            assert result.returncode == 0 and result.stdout.strip() == REPLY, result
            check_success(selected, seen, public)
            effort = f'; reasoning.effort={selected.effort}' if selected.effort else ''
            print(f'OK {mode} {selected.key}: discovery + scoped models + POST {selected.path}; '
                  f'model={selected.model}{effort}; streamed reply verified')


def catalog_boundary(binary, items):
    selected = items[1]
    with fixture(binary, items, selected) as (cli, env, work, seen, public):
        result = subprocess.run([str(cli), 'models', '-p', selected.key, '--json'],
                                cwd=work, env=env, stdin=subprocess.DEVNULL, text=True,
                                capture_output=True, timeout=6)
        assert result.returncode == 1 and not result.stdout and 'model discovery failed' in result.stderr, result
        assert not seen and not public, (seen, public)
    print('OK current delegated live listing: no new native route')


def launch_only(binary, items):
    # Both alternatives can start new native sessions. Refusal here must be
    # a switch boundary, not an unrelated model/selection denial.
    selected, other = items
    with fixture(binary, items, selected) as (cli, env, work, seen, public):
        args = [str(cli), 'chat', '-p', selected.pin, '--no-session', '--skills', 'none', '--tools', 'none']
        env['TERM'] = 'xterm-256color'
        with closing(Terminal(str(cli), args, env, work, 34, 160)) as tty:
            tty.expect_idle(timeout=5)
            for pin, message in (
                (f'{selected.key}:{ALT_MODEL}', 'launch-only provider route'),
                (other.pin, 'no supported native switch route'),
            ):
                tty.send(f'/model {pin}\r'.encode())
                tty.expect(message, timeout=5)
                tty.expect_idle(timeout=5)
                assert not seen and not public, (seen, public)
            tty.send((PROMPT + '\r').encode())
            tty.expect(REPLY, timeout=6)
            tty.expect_idle(timeout=5)
            tty.send(b'/quit\r')
            tty.finish(timeout=4)
        check_success(selected, seen, public)
    print('OK current rebind: refused same-key model and cross-key profile changes; retained launch binding streamed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, metavar='ABS_BINARY')
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    items = profiles()
    for selected in items:
        drive(args.binary, args.mode, items, selected)
    if args.mode == 'current':
        # Release-specific gaps only; evergreen tests cover durable identity,
        # permission and transport invariants without freezing these limits.
        for gap in ('structured model mapping', 'HTTP file-token reference',
                    'canonical selection only', 'other alias only', 'empty selection without a custom base',
                    'direct alias', 'direct profile'):
            drive(args.binary, args.mode, items, items[1], gap)
        reserved = Profile('reserved-check', '/fixture/other', 'glm-5.2', 'chat/completions')
        drive(args.binary, args.mode, (items[0], reserved), reserved, 'pinned family')
        catalog_boundary(args.binary, items)
        launch_only(args.binary, items)


if __name__ == '__main__':
    main()
