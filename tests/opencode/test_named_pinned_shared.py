#!/usr/bin/env python3
"""Repeated Web Responses and PTY approval on named pinned routes (loopback only)."""

from collections import deque
from contextlib import closing
import json
import os
from pathlib import Path
from shutil import copy2
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt, tool_names
from web_agent_parity import http, request_body
from chat_session_fixture import Terminal
from opencode_fixture import answer, call, resp
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import Handler, tool_events, wire
from test_named_scoped_shared import conversation


FAMILY = 'opencode-go'
WEB, CHAT = 'review-lab', 'command-lab'
WEB_BASE, CHAT_MODEL = 'gpt-6-luna', 'deepseek-v4.1-flash'
WEB_MODEL = WEB_BASE + '-high'
DISCOVERY = '/_proxy/client/v2/providers'
PUBLIC = '/catalog/api.json'
MOUNTS = {WEB: '/fixture/review/v1', CHAT: '/fixture/commands/v1', FAMILY: '/fixture/decoy/v1'}
ENDPOINT = {WEB: MOUNTS[WEB] + '/responses', CHAT: MOUNTS[CHAT] + '/chat/completions'}
TOKEN = 'synthetic-shared-caller'
LOCAL = {WEB: [WEB_BASE, WEB_MODEL], CHAT: [CHAT_MODEL], FAMILY: [WEB_BASE, WEB_MODEL, CHAT_MODEL]}
PRIVATE_HEADERS = {'authorization', 'proxy-authorization', 'cookie', 'x-api-key', 'x-goog-api-key',
                   'x-fixture-direct', 'x-opencode-client', 'x-opencode-session', 'session_id'}


class Shared(Fixture):
    def __init__(self, binary):
        super().__init__()
        self.source = binary
        self.trace, self.pending = [], deque()
        self.revision = 1
        self.grants = {**LOCAL, CHAT: LOCAL[FAMILY]}

    def _setup(self, root):
        super()._setup(root)
        isolated = root / 'standalone'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        copy2(self.source, self.binary)
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        self.env.update(PATH=str(isolated), TERM='xterm-256color', NO_PROXY='127.0.0.1',
                        no_proxy='127.0.0.1', OPENCODE_CATALOG_BASE_URL=self.provider_url + '/catalog')
        providers = ''.join(f'''  {key}:
    type: {FAMILY}
    model: {model}
    allowed_models: {json.dumps(LOCAL[key])}
    base_url: {self.provider_url}/direct-trap/{key}
    api_key: synthetic-inactive-{key}
    headers:
      X-Fixture-Direct: synthetic-inactive-{key}
''' for key, model in ((WEB, WEB_BASE), (CHAT, CHAT_MODEL), (FAMILY, WEB_BASE)))
        self.config.write_text(f'''default_provider: {WEB}
provider_discovery: config
providers:
{providers}proxy:
  url: {self.provider_url}
  token: {TOKEN}
  providers: [{WEB}, {CHAT}]
serve:
  auto_title: false
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def discovery(self):
        return {'revision': self.revision, 'providers': [
            {'id': key, 'family': 'inference', 'config': {'type': FAMILY, 'allowed_models': self.grants[key]},
             'routes': [{'name': 'route-' + key, 'profile': FAMILY, 'local_prefix': MOUNTS[key] + '/',
                         'websocket': False}]}
            for key in (FAMILY, CHAT, WEB)]}

    def _handler(self):
        fx = self

        class Peer(Handler):
            def reject(self):
                self.record(fx.trace)
                self.deny()

            do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = reject

            def do_GET(self):
                headers = self.record(fx.trace)
                if self.path == PUBLIC:
                    if PRIVATE_HEADERS & headers.keys():
                        return self.deny()
                    return self.doc({FAMILY: {'npm': '@ai-sdk/openai-compatible', 'models': {
                        WEB_BASE: {'id': WEB_BASE, 'provider': {'npm': '@ai-sdk/openai'},
                                   'reasoning_options': [{'type': 'effort', 'values': ['high']}]},
                        CHAT_MODEL: {'id': CHAT_MODEL},
                    }}, WEB: {'npm': '@ai-sdk/openai-compatible', 'models': {WEB_BASE: {'id': WEB_BASE}}}})
                if headers.get('authorization') != ['Bearer ' + TOKEN] or 'x-fixture-direct' in headers:
                    return self.deny()
                if self.path == DISCOVERY:
                    return self.doc(fx.discovery())
                for key, ids in ((WEB, [WEB_BASE]), (CHAT, [CHAT_MODEL])):
                    if self.path == MOUNTS[key] + '/models':
                        return self.doc({'data': [{'id': model} for model in ids]})
                return self.deny()

            def do_POST(self):
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 1_048_576 else None
                except (ValueError, OSError):
                    body = None
                headers = self.record(fx.trace, body)
                if (not isinstance(body, dict) or headers.get('authorization') != ['Bearer ' + TOKEN]
                        or 'x-fixture-direct' in headers or not fx.pending or self.path != fx.pending[0][0]):
                    return self.deny()
                _, payload = fx.pending.popleft()
                self.reply(200, payload, 'text/event-stream')

        return Peer

    def queue(self, key, rows):
        self.pending.append((ENDPOINT[key], wire(rows, responses=key == WEB)))

    def safe(self, value):
        assert not any(secret in value for secret in (TOKEN, self.token, 'synthetic-inactive-'))

    def take(self, key, *, fresh=True, pending=0):
        calls = [(method, path) for method, path, _, _ in self.trace]
        expected = [('GET', DISCOVERY), ('GET', MOUNTS[key] + '/models')] if fresh else []
        assert [item for item in calls if item[1] != PUBLIC] == expected + [('POST', ENDPOINT[key])], calls
        assert calls.count(('GET', PUBLIC)) <= int(fresh) and len(self.pending) == pending, calls
        for method, path, headers, body in self.trace:
            if path == PUBLIC:
                assert not PRIVATE_HEADERS & headers.keys()
            else:
                assert headers.get('authorization') == ['Bearer ' + TOKEN]
                assert not {'proxy-authorization', 'cookie', 'x-fixture-direct'} & headers.keys()
            if method == 'GET':
                assert body is None
        _, _, headers, body = self.trace[-1]
        self.trace.clear()
        self.safe(json.dumps(body))
        assert body['stream'] is True and headers.get('x-opencode-session', [''])[0]
        if key == WEB:
            assert body['model'] == WEB_BASE and body['reasoning']['effort'] == 'high'
            assert body.get('store') is not True and {'messages', 'previous_response_id'}.isdisjoint(body)
        else:
            assert body['model'] == CHAT_MODEL and 'input' not in body
        return body

    def idle(self):
        assert not self.trace and not self.pending, [(method, path) for method, path, _, _ in self.trace]

    def assert_clean(self):
        super().assert_clean()
        self.idle()
        assert list(self.binary.parent.iterdir()) == [self.binary]


def web_journey(fx):
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', f'{WEB}:{WEB_MODEL}')) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, provider=WEB, model=WEB_MODEL, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            data.update(provider=provider, model=model)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember turquoise.', 'Noted turquoise.'), ('Which color?', 'Turquoise.')):
            for overrides in ({'provider': CHAT, 'model': CHAT_MODEL}, {'provider': FAMILY}, {'model': WEB_BASE}):
                with post('Do not change the startup selection.', **overrides) as response:
                    assert response.status == 400, response.status
                fx.idle()
            if previous:
                # Only this grant changes; the nearby and canonical rows still
                # advertise it, and the scoped/public model catalogs are unchanged.
                fx.grants[WEB] = [CHAT_MODEL]
                fx.revision += 1
                with post('Do not dispatch this revoked turn.') as response:
                    rejected = finish(events(response), 'response.failed')
                assert not text_of(rejected)
                fx.safe(json.dumps(rejected))
                (method, path, headers, body), = fx.trace
                assert (method, path, body) == ('GET', DISCOVERY, None)
                assert headers.get('authorization') == ['Bearer ' + TOKEN]
                fx.trace.clear()
                fx.grants[WEB] = LOCAL[WEB]
                fx.revision += 1

            fx.queue(WEB, resp(reply))
            with post(prompt) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or sid == next_sid) and rid and rid != previous
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                fx.safe(json.dumps(result))
                sid, previous = next_sid, rid
            body = fx.take(WEB)
            history.append(('user', prompt))
            assert conversation(body['input']) == history and not body.get('tools') and 'tool_choice' not in body
            history.append(('assistant', reply))

        fx.queue(WEB, tool_events('read_file', {'path': fx.read_path.name}, 'call_ungranted'))
        with post('Do not run any unsolicited tools.', new=True) as response:
            denied = finish(events(response), 'response.failed')
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in denied)
        body = fx.take(WEB)
        assert not body.get('tools') and not opened()
        fx.safe(json.dumps(denied))
        assert fx.read_value not in json.dumps(body) + json.dumps(denied)


def chat_journey(fx):
    target = fx.workspace / 'draft.txt'
    draft, reviewed = 'status: draft', 'status: reviewed'
    target.write_text(draft + '\n', encoding='utf-8')
    pin = f'{CHAT}:{CHAT_MODEL}'
    argv = [str(fx.binary), 'chat', '-p', pin, '--no-session', '--no-search', '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), argv, fx.env, fx.workspace, 34, 160)) as tty:
        tty.expect_idle(timeout=5)
        for index, (prompt, reply, decision) in enumerate((
            ('Propose the note edit.', 'Edit declined.', b'n'),
            ('Apply the same note edit.', 'Edit approved.', b'y'),
        )):
            tty.send(f'/model {CHAT}:{WEB_BASE}\r'.encode())
            tty.expect('allowed_models', timeout=5)
            tty.send(b'/model\r')
            tty.expect(f'Current model: {pin}', timeout=5)
            fx.idle()

            ident = f'call_draft_{index}'
            action = dict(path=target.name, old_text=draft, new_text=reviewed)
            fx.queue(CHAT, call('edit_file', action, ident))
            fx.queue(CHAT, answer(reply))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == draft + '\n'
            history.append(('user', prompt))
            body = fx.take(CHAT, pending=1)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            body = fx.take(CHAT, fresh=False)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            output = receipt(body['messages'], ident, 'edit_file', action)
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == reviewed + '\n'
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == draft + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.safe(tty.screen())


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Shared(Path(sys.argv[1])) as fixture:
        web_journey(fixture)
        chat_journey(fixture)
    print('PASS: named pinned Web turns respect per-turn binding and PTY edits require approval (loopback only)')
