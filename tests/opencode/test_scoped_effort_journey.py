#!/usr/bin/env python3
"""Standalone delegated effort: real tool continuations and shared dispatch policy."""

from contextlib import closing
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_parity import http, request_body
from edit_fixture import EditPty
from opencode_fixture import OC, answer, call, gcall, gem, mcall, msg, rcall, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from test_web_agent_controls import events, finish, text_of
from test_scoped_journey import public_peer, receipt
from test_scoped_shared import (CHAT_MODEL, COMMAND, DISCOVERY, MOUNT, PROVIDER, PROXY_TOKEN,
                             RESPONSE_MODEL, SharedFixture, tool_events, wire)


PROTOCOLS = (
    ('chat', '@ai-sdk/openai-compatible', 'chat/completions', call, answer),
    ('responses', '@ai-sdk/openai', 'responses', rcall, resp),
    ('messages', '@ai-sdk/anthropic', 'messages/v1/messages', mcall, msg),
    ('gemini', '@ai-sdk/google', 'gemini/models/{model}:streamGenerateContent?alt=sse', gcall, gem),
)


def metadata(npm, budget=False):
    options = ([{'type': 'budget_tokens', 'min': 1200, 'max': 3000}] if budget else
               [{'type': 'effort', 'values': ['low', 'medium', 'high']}])
    return {'provider': {'npm': npm}, 'limit': {'output': 4096}, 'reasoning_options': options}


def effort_wire(body, family, model, effort=True):
    if family != 'gemini':
        assert body['model'] == model and body['stream'] is True, (family, body)
    if family == 'chat':
        assert body.get('reasoning_effort') == ('high' if effort else None), body
    elif family == 'responses':
        assert body.get('reasoning') == ({'effort': 'high', 'summary': 'auto'} if effort else None), body
        assert body['store'] is False
    elif family == 'messages':
        assert body['thinking'] == {'type': 'enabled', 'budget_tokens': 1500}, body
        assert body['max_tokens'] == 4096 and 'output_config' not in body, body
    else:
        assert body['generationConfig']['thinkingConfig'] == {'thinkingBudget': 1500}, body


def ask_journey(binary, family, npm, path_template, tool, final):
    with OC(binary) as fx, public_peer() as public:
        fx.env.update(PATH=str(fx.binary.parent), OPENCODE_CATALOG_BASE_URL=public.url + '/meta')
        assert list(fx.binary.parent.iterdir()) == [fx.binary] and not fx.binary.samefile(binary)
        model = 'journeylab-' + uuid4().hex
        selected = model.upper() + '-HiGh'
        # Both the exact requested selector and its underlying model are allowed.
        # The availability list only carries the real model, not synthetic selectors.
        fx.config.write_text(f'''\
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {model}
    allowed_models: [{model}, {selected}]
    base_url: {fx.url}/inactive-direct
proxy:
  url: {fx.url}
  token: {fx.token}
  providers: [opencode-go]
''', encoding='utf-8')
        fx.config.chmod(0o600)
        fx.catalog = {'data': [{'id': model}]}
        public.document = {PROVIDER: {'models': {model: metadata(npm, family in ('messages', 'gemini'))}}}
        witness, other, reply = (uuid4().hex for _ in range(3))
        note = fx.root / 'sample.txt'
        note.write_text(other + '\n' + witness + '\n', encoding='utf-8')
        args = {'path': note.name, 'start_line': 2, 'end_line': 2}
        ident = 'toolu_read_' + family
        sig = {'signature': 'Zml4dHVyZQ=='} if family == 'gemini' else {}
        fx.turns = [tool('read_file', args, ident, **sig), final(reply)]
        prompt = 'Read line 2 in sample.txt. Synthetic request ' + uuid4().hex
        with watch_effect(note, opens=True) as touched:
            result = fx.run('ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
                            '--tools', 'read_file', '-p', f'{PROVIDER}:{selected}', prompt)
            trace = [(r['method'], r['path']) for r in fx.requests]
            assert result.returncode == 0 and result.stdout.strip() == reply, (family, result, trace)
            hits = touched()
            assert hits and all(mask == 0x20 for mask in hits), f'{family}: expected a real read and no write'
        assert note.read_text(encoding='utf-8') == other + '\n' + witness + '\n'
        endpoint = '/fixture/oc/' + path_template.format(model=model)
        assert trace == [('GET', DISCOVERY), ('GET', '/fixture/oc/models')] + [('POST', endpoint)] * 2, trace
        assert not fx.turns
        [(method, path, headers)] = public.seen
        assert (method, path) == ('GET', '/meta/api.json')
        assert not {'authorization', 'x-api-key', 'x-goog-api-key', 'x-opencode-session'} & headers.keys()
        initial, replay = [p['body'] for p in fx.posts]
        assert prompt in json.dumps(initial) and witness not in json.dumps(initial)
        assert other not in json.dumps(replay)
        session = fx.posts[0]['headers'].get('x-opencode-session')
        for post in fx.posts:
            assert session and post['headers'].get('x-opencode-session') == session, family
            assert post['headers'].get('x-opencode-client') == 'term-llm', family
            effort_wire(post['body'], family, model)
        receipt(family, replay, ident, '2: ' + witness)
        assert list(fx.binary.parent.iterdir()) == [fx.binary]


class SharedJourney(SharedFixture):
    """Extend the short private web agent setup with advertised effort on two models."""

    def configure(self, binary):
        super().configure(binary)
        config = self.config.read_text(encoding='utf-8')
        self.config.write_text(config.replace(
            f'allowed_models: [{RESPONSE_MODEL}, {CHAT_MODEL}]',
            f'allowed_models: [{RESPONSE_MODEL}, {RESPONSE_MODEL}-high, {CHAT_MODEL}, {CHAT_MODEL}-high]'),
            encoding='utf-8')

    def attach(self, public):
        self.listener = public
        self.env['OPENCODE_CATALOG_BASE_URL'] = public.url + '/meta'
        public.document = {PROVIDER: {'models': {
            RESPONSE_MODEL: metadata('@ai-sdk/openai'), CHAT_MODEL: metadata('@ai-sdk/openai-compatible'),
        }}}

    def take(self, path):
        assert [(verb, uri) for verb, uri, _, _ in self.scoped] == [
            ('GET', DISCOVERY), ('GET', MOUNT + '/models'), ('POST', path)]
        for verb, _, headers, body in self.scoped:
            assert headers.get('authorization') == ['Bearer ' + PROXY_TOKEN]
            assert 'x-fixture-direct' not in headers
            assert (verb == 'GET') == (body is None)
            self.redact_check(json.dumps(body))
        [(verb, uri, public_headers)] = self.listener.seen
        assert (verb, uri) == ('GET', '/meta/api.json'), self.listener.seen
        prohibited = {'authorization', 'x-api-key', 'x-goog-api-key', 'proxy-authorization',
                      'x-opencode-client', 'x-opencode-session', 'session_id', 'cookie', 'x-fixture-direct'}
        assert not prohibited & public_headers.keys()
        self.redact_check(json.dumps(public_headers))
        assert not self.replies, 'missing provider submission'
        self.listener.seen.clear()
        self.scoped.clear()
        return headers, body

    def assert_idle(self):
        assert not self.scoped and not self.listener.seen and not self.replies


def exec_journey(fx):
    endpoint = MOUNT + '/chat/completions'
    fx.replies.append((endpoint, wire(call('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'preview only', 'likelihood': 9},
    ]}), responses=False)))
    result = fx.run('exec', '--print-only', '-n', '1', '-p', f'{PROVIDER}:{CHAT_MODEL}-high',
                    'Suggest one fixture command.')
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    assert not (fx.workspace / 'must-not-run').exists(), 'print-only executed the proposed command'
    _, body = fx.take(endpoint)
    effort_wire(body, 'chat', CHAT_MODEL)
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}


def edit_journey(fx):
    endpoint = MOUNT + '/responses'
    target = fx.workspace / TARGET
    target.write_text(BEFORE, encoding='utf-8')
    args = ['edit', '--no-session', '-p', f'{PROVIDER}:{RESPONSE_MODEL}-high', '-f', TARGET, REQUEST]
    before = target.stat()
    for decision, expected in ((b'n', 2), (b'y', 0)):
        fx.replies.append((endpoint, wire(resp(PROPOSAL))))
        with closing(EditPty([fx.binary, *args], fx.workspace, fx.env, 30, 110)) as tty:
            tty.expect('Apply? y/n (Esc declines)')
            assert all(line.encode() in tty.output for line in EXPECTED_DIFF.splitlines())
            assert target.read_text(encoding='utf-8') == BEFORE and target.stat().st_ino == before.st_ino
            _, body = fx.take(endpoint)
            effort_wire(body, 'responses', RESPONSE_MODEL)
            assert not body.get('tools') and 'tool_choice' not in body
            tty.send(decision)
            code, output = tty.finish()
            fx.redact_check(output)
            assert code == expected, (decision, code, output)
        if decision == b'n':
            assert target.read_text(encoding='utf-8') == BEFORE and target.stat().st_mtime_ns == before.st_mtime_ns
    assert target.read_text(encoding='utf-8') == BEFORE.replace('status: draft', 'status: reviewed')


def web_journey(fx):
    endpoint = MOUNT + '/responses'
    plain = fx.config.read_text(encoding='utf-8')
    fx.config.write_text(plain.replace(f'model: {RESPONSE_MODEL}', f'model: {RESPONSE_MODEL}-high'),
                         encoding='utf-8')
    with fx.serve(fx.binary, profile=False) as server, watch_effect(fx.read_path, opens=True) as touched:
        fx.replies.append((endpoint, wire(resp('First web answer'))))
        data, key = request_body('', 'Select the approved effort.')
        data.update(provider=PROVIDER, model=RESPONSE_MODEL + '-high')
        with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
            result = finish(events(response), 'response.completed')
            sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
            assert sid and rid and text_of(result) == 'First web answer', result
        _, body = fx.take(endpoint)
        effort_wire(body, 'responses', RESPONSE_MODEL)
        assert not body.get('tools')

        assert result[-1]['response']['model'] == RESPONSE_MODEL + '-high'
        # The base is allowed for wire use, not as a live Web override. Even
        # an operator changing the file does not alter this startup snapshot.
        fx.config.write_text(plain, encoding='utf-8')
        for other in (RESPONSE_MODEL + '-low', RESPONSE_MODEL):
            rejected, key = request_body('', 'Do not switch the selected effort.', previous=rid)
            rejected.update(provider=PROVIDER, model=other)
            with http(server, fx, 'POST', '/v1/responses', body=rejected, sid=sid, request_id=key) as denied:
                assert denied.status == 400, denied.status
            fx.assert_idle()

        # Resolve the same startup selection afresh. The provider still cannot
        # grant itself read access in the next turn.
        fx.replies.append((endpoint, wire(tool_events('read_file', {'path': fx.read_path.name}, 'call_unsolicited'))))
        data, key = request_body('', 'Continue with the same model.', previous=rid)
        data.update(provider=PROVIDER, model=RESPONSE_MODEL + '-high')
        with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
            rejected = finish(events(response), 'response.failed')
            assert not any(item['type'].startswith(('response.approval.', 'response.tool_exec.')) for item in rejected)
        _, body = fx.take(endpoint)
        effort_wire(body, 'responses', RESPONSE_MODEL)
        assert not body.get('tools') and not touched()
        fx.assert_idle()

    # A new launch with the plain startup selector must not inherit the effort.
    with fx.serve(fx.binary, profile=False) as server:
        fx.replies.append((endpoint, wire(resp('Plain web answer'))))
        data, key = request_body('', 'Use the plain model now.')
        data.update(provider=PROVIDER, model=RESPONSE_MODEL)
        with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
            result = finish(events(response), 'response.completed')
            assert text_of(result) == 'Plain web answer', result
        _, body = fx.take(endpoint)
        effort_wire(body, 'responses', RESPONSE_MODEL, effort=False)
        assert not body.get('tools')


def check(binary):
    for row in PROTOCOLS:
        ask_journey(binary, *row)
    with SharedJourney() as fx, public_peer() as public:
        fx.configure(binary)
        fx.attach(public)
        exec_journey(fx)
        edit_journey(fx)
        web_journey(fx)
        fx.assert_idle()
        assert list(fx.binary.parent.iterdir()) == [fx.binary]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: four standalone effortful read_file loops and shared exec, edit, and web policy')
