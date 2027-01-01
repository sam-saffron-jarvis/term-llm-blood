#!/usr/bin/env python3
"""Scoped OpenCode Go family wire/replay assertions against synthetic loopback only."""

from base64 import b64encode
from dataclasses import dataclass, replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Callable
from uuid import uuid4

sys.dont_write_bytecode = True
from web_agent_fixture import Fixture, receipt
from scoped_parity import check_public, public_origin
from opencode_fixture import answer, call, gcall, gem, mcall, msg, rcall, resp
from test_grok_journey import FixtureHandler


PROVIDER = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
TOOL = 'read_file'
FILE = 'observation-family.txt'
ARGS = {'path': FILE, 'start_line': 2, 'end_line': 2}
REQUESTED = 9473
BINDING_BETA = 'thinking-binding-controls-2026-08-01'


@dataclass(frozen=True)
class Protocol:
    npm: str
    path: str
    finish: Callable[[str], list[dict]]
    history: str
    cap: str


PROTOCOLS = {
    'chat': Protocol('@ai-sdk/openai-compatible', '/chat/completions', answer, 'messages', 'max_tokens'),
    'responses': Protocol('@ai-sdk/openai', '/responses', resp, 'input', 'max_output_tokens'),
    'gemini': Protocol('@ai-sdk/google', '/gemini/models/{model}:streamGenerateContent?alt=sse',
                       gem, 'contents', 'maxOutputTokens'),
    'messages': Protocol('@ai-sdk/anthropic', '/messages/v1/messages', msg, 'messages', 'max_tokens'),
}


@dataclass(frozen=True)
class Model:
    id: str
    family: str
    cap: int
    efforts: tuple = ('high',)
    budget: int = 0

    @property
    def metadata(self):
        options = []
        if self.budget:
            options.append({'type': 'budget_tokens', 'min': 1200, 'max': self.budget})
        if self.efforts:
            options.append({'type': 'effort', 'values': list(self.efforts)})
        return {'id': self.id, 'provider': {'npm': PROTOCOLS[self.family].npm},
                'limit': {'output': self.cap}, 'reasoning_options': options}


PINNED = (
    (Model('deepseek-v4.1-flash', 'chat', 4951), 'deepseek-v4.1-flahs'),
    (Model('gpt-6-luna', 'responses', 4967), 'gpt-6-lunaa'),
    (Model('gemini-4-argon', 'gemini', 4969), 'gemini-4-arogn'),
    (Model('claude-haiku-5-5', 'messages', 4973), 'claude-haiku-5-55'),
)


class FamilyFixture(Fixture):
    def __init__(self, source, selector, models, wire, *, replay, effort):
        super().__init__()
        self.source, self.selector, self.models, self.wire = source, selector, models, wire
        self.replay, self.effort = replay, effort
        nonce = uuid4().hex
        self.key = 'field-desk'
        self.mount = f'/scopes/{nonce}/field-desk'
        self.session = []
        self.trace, self.bodies = [], []
        self.direct = 'unused-direct-' + nonce
        self.call_id = 'call_' + nonce
        self.witness, self.outside = 'Synthetic observation 雪 ' + nonce, 'Unrequested ' + nonce
        self.prompt = ('Read only line two of ' + FILE + '.' if replay else 'Return the reply marker.')
        self.reply = 'Scoped fixture completed: ' + nonce
        self.signature = b64encode(('fixture-signature-' + nonce).encode()).decode()
        self.protocol = PROTOCOLS[wire.family]
        self.post_path = self.mount + self.protocol.path.format(model=wire.id)
        self.allow = sorted({selector, *(model.id for model in models)})
        self.turns = ([self.tool_turn()] if replay else []) + [self.protocol.finish(self.reply)]

    def tool_turn(self):
        if self.wire.family == 'gemini':
            return gcall(TOOL, ARGS, self.call_id, self.signature)
        if self.wire.family == 'messages':
            return mcall(TOOL, ARGS, self.call_id)
        if self.wire.family == 'responses':
            complete, = rcall(TOOL, ARGS, self.call_id)
            item, = complete['response']['output']
            return [
                {'type': 'response.output_item.added', 'output_index': 0,
                 'item': {**item, 'status': 'in_progress', 'arguments': ''}},
                {'type': 'response.function_call_arguments.delta', 'output_index': 0,
                 'item_id': item['id'], 'delta': item['arguments']},
                {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
                complete,
            ]
        events = call(TOOL, ARGS, self.call_id)
        # DeepSeek requires an explicit empty reasoning_content on replay even
        # when the tool stream had no reasoning delta at all.
        del events[0]['choices'][0]['delta']['reasoning_content']
        return events

    def row(self, key, mount):
        return {'id': key, 'family': 'inference', 'config': {
            'type': PROVIDER, 'allowed_models': self.allow}, 'routes': [{
                'name': 'mount-' + key, 'profile': PROVIDER, 'local_prefix': mount + '/',
                'websocket': False,
            }]}

    def _setup(self, root):
        super()._setup(root)
        isolated = root / 'only-cli'
        isolated.mkdir(mode=0o700)
        self.binary = isolated / 'term-llm'
        shutil.copy2(self.source, self.binary)
        self.only_cli()
        (self.workspace / FILE).write_text(f'{self.outside}\n{self.witness}\n{self.outside}\n', encoding='utf-8')
        self.env.update(PATH=str(isolated), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        self.config.write_text(f'''default_provider: {self.key}
provider_discovery: config
providers:
  {self.key}:
    type: {PROVIDER}
    model: {json.dumps(self.wire.id)}
    base_url: "{self.provider_url}/blocked-direct"
    api_key: "{self.direct}"
    allowed_models: {json.dumps(self.allow)}
proxy:
  url: "{self.provider_url}"
  token: "{self.token}"
  providers: [{self.key}]
skills:
  enabled: false
''', encoding='utf-8')
        self.config.chmod(0o600)

    def only_cli(self):
        assert not self.binary.is_symlink() and not self.binary.samefile(self.source)
        assert list(self.binary.parent.iterdir()) == [self.binary], 'found an SDK beside the CLI'

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                operation = self.command, self.path
                fx.trace.append(operation)
                try:
                    # Authorization differs by protocol. No ambient direct key,
                    # cookies or headers from a different family may cross it.
                    post = self.command == 'POST'
                    family = fx.wire.family if post else ''
                    auth = None if family == 'messages' else ['Bearer ' + fx.token]
                    assert self.headers.get_all('Authorization') == auth, 'wrong bearer custody'
                    assert self.headers.get_all('X-Api-Key') == ([fx.token] if family == 'messages' else None)
                    assert self.headers.get_all('X-Goog-Api-Key') == ([fx.token] if family == 'gemini' else None)
                    assert fx.direct not in str(self.headers)
                    assert not {'cookie', 'proxy-authorization'} & {name.lower() for name in self.headers}
                    if operation == ('GET', DISCOVERY):
                        return self.doc(200, {'revision': 4, 'providers': [
                            fx.row(PROVIDER, '/decoy'), fx.row(fx.key, fx.mount),
                        ]})
                    assert self.headers.get('X-OpenCode-Client') == 'term-llm'
                    session = self.headers.get('X-OpenCode-Session')
                    assert session and session.strip() == session
                    if operation == ('GET', fx.mount + '/models'):
                        return self.doc(200, {'data': [{'id': model.id} for model in fx.models]})
                    assert operation == ('POST', fx.post_path), 'wrong route or wire family'
                    assert self.headers.get_content_type() == 'application/json'
                    if family == 'messages':
                        assert self.headers.get('Anthropic-Version')
                        beta = ','.join(self.headers.get_all('Anthropic-Beta') or [])
                        binding = BINDING_BETA in [part.strip() for part in beta.split(',')]
                        assert binding == (fx.wire.id == 'claude-haiku-5-5'), 'incorrect adaptive binding beta'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024
                    fx.bodies.append(json.loads(self.rfile.read(size)))
                    fx.session.append(session)
                    assert fx.turns, 'unexpected inference or retry'
                    events = fx.turns.pop(0)
                    chunks = [((f'event: {row["type"]}\n' if family in ('messages', 'responses') else '')
                               + 'data: ' + json.dumps(row, ensure_ascii=False) + '\n\n').encode()
                              for row in events]
                    if family == 'chat':
                        chunks.append(b'data: [DONE]\n\n')
                    return self.reply(200, 'text/event-stream', chunks)
                except (AssertionError, KeyError, OSError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    return self.deny()

            do_CONNECT = do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = route

        return Peer

    def run_ask(self, requested=REQUESTED):
        limit = ['--max-output-tokens', str(requested)] if requested else []
        metadata = {PROVIDER: {'npm': '@ai-sdk/openai-compatible',
                               'models': {model.id: model.metadata for model in self.models}}}
        with public_origin(metadata) as (mirror, public):
            result = subprocess.run(
                [self.binary, 'ask', '--porcelain', '--no-session', '--no-search',
                 '--skills', 'none', '--tools', TOOL, '--approval', 'prompt',
                 *limit, '-p', f'{self.key}:{self.selector}', self.prompt],
                cwd=self.workspace, env=dict(self.env, OPENCODE_CATALOG_BASE_URL=mirror),
                stdin=subprocess.DEVNULL, text=True, encoding='utf-8', capture_output=True, timeout=5,
            )
        self.assert_clean()
        self.only_cli()
        assert not any(value in result.stdout + result.stderr for value in
                       (self.token, self.direct, self.outside, self.signature)), 'private fixture data in output'
        return result, public

    def verify_wire(self, body):
        family = self.wire.family
        assert self.prompt in json.dumps(body) and self.outside not in json.dumps(body)
        assert self.token not in json.dumps(body) and self.direct not in json.dumps(body)
        if family == 'gemini':
            assert 'model' not in body
            config = body['generationConfig']
            assert config[self.protocol.cap] == self.wire.cap
            assert config.get('thinkingConfig') == ({'thinkingLevel': self.effort.upper()} if self.effort else None)
        else:
            assert body['model'] == self.wire.id and body['stream'] is True
            assert body[self.protocol.cap] == self.wire.cap
            if family == 'chat':
                assert body.get('reasoning_effort') == (self.effort or None)
            elif family == 'responses':
                assert body['store'] is False and 'previous_response_id' not in body and 'messages' not in body
                assert body['include'] == ['reasoning.encrypted_content']
                assert body.get('reasoning') == ({'effort': self.effort, 'summary': 'auto'} if self.effort else None)
            else:
                if self.wire.id == 'claude-haiku-5-5':
                    assert body['thinking'] == {'type': 'adaptive', 'display': 'summarized', 'block_binding': {
                        'prefix_mismatch_behavior': 'drop_block'}}
                else:
                    assert 'thinking' not in body
                assert body.get('output_config') == ({'effort': self.effort} if self.effort else None)

        tools = body.get('tools') or []
        if family == 'chat':
            assert all(tool['type'] == 'function' for tool in tools)
            tools = [tool['function'] for tool in tools]
        elif family == 'gemini':
            assert all(set(group) == {'functionDeclarations'} and len(group['functionDeclarations']) == 1
                       for group in tools)
            tools = [group['functionDeclarations'][0] for group in tools]
            assert body['toolConfig'] == {'functionCallingConfig': {'mode': 'AUTO'}}
        assert sorted(tool['name'] for tool in tools) == ['manage_workspace', TOOL]
        tool, = (info for info in tools if info['name'] == TOOL)
        schema = tool['input_schema' if family == 'messages' else 'parameters']
        assert schema['type'].lower() == 'object' and schema['properties']['path']['type'].lower() == 'string'

    def verify_replay(self):
        family = self.wire.family
        result = '2: ' + self.witness
        first, second = [body[self.protocol.history] for body in self.bodies]
        assert self.witness not in json.dumps(first, ensure_ascii=False), 'tool result was leaked before execution'
        if family == 'chat':
            assert receipt(second, self.call_id, TOOL, ARGS) == result
            assert second[-2]['reasoning_content'] == ''
        elif family == 'responses':
            call_item, output = second[-2:]
            assert call_item['type'] == 'function_call' and call_item['call_id'] == self.call_id
            assert call_item['name'] == TOOL and json.loads(call_item['arguments']) == ARGS
            assert output['type'] == 'function_call_output' and output['call_id'] == self.call_id
            assert output['output'] == result
        elif family == 'gemini':
            assert second == first + [
                {'role': 'model', 'parts': [{'thoughtSignature': self.signature, 'functionCall': {
                    'id': self.call_id, 'name': TOOL, 'args': ARGS}}]},
                {'role': 'user', 'parts': [{'thoughtSignature': self.signature, 'functionResponse': {
                    'id': self.call_id, 'name': TOOL, 'response': {'output': result}}}]},
            ]
        else:
            assert second == first + [
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': self.call_id,
                                                  'name': TOOL, 'input': ARGS}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': self.call_id,
                                             'content': result}]},
            ]


def positive(source, selector, models, wire, *, replay=False, effort='', requested=REQUESTED):
    with FamilyFixture(source, selector, models, wire, replay=replay, effort=effort) as fx:
        result, public = fx.run_ask(requested)
        expected = [('GET', DISCOVERY), ('GET', fx.mount + '/models'),
                    *[('POST', fx.post_path)] * (2 if replay else 1)]
        assert result.returncode == 0 and result.stdout.strip() == fx.reply, (selector, result, fx.trace)
        assert fx.trace == expected and not fx.turns, (selector, fx.trace)
        assert len(set(fx.session)) == 1, (selector, 'tool replay lost scoped session')
        check_public(public, fx.token)
        assert not any(value in str(public[0][2]) for value in (fx.direct, fx.prompt, fx.signature))
        for body in fx.bodies:
            fx.verify_wire(body)
        if replay:
            fx.verify_replay()


def check_positive(source):
    for model, _ in PINNED:
        positive(source, model.id, (model,), model)
        positive(source, model.id + '-high', (model,), model, replay=True, effort='high')
    # A catalog budget clears the effort for Haiku while keeping adaptive
    # thinking (and its beta header), unlike ordinary Messages budget models.
    haiku = replace(PINNED[3][0], efforts=(), budget=3000)
    positive(source, haiku.id + '-high', (haiku,), haiku)
    # A scoped default may exceed the old canonical Haiku limit; an
    # effort-only Qwen row must not borrow a canonical thinking budget.
    large = replace(haiku, cap=136000)
    positive(source, large.id, (large,), large, requested=None)
    qwen = Model('qwen3.7-plus', 'messages', 5011)
    positive(source, qwen.id + '-high', (qwen,), qwen, replay=True, effort='high')
    deepseek = PINNED[0][0]
    fast = replace(deepseek, id=deepseek.id + '-fast', cap=4999)
    positive(source, fast.id, (deepseek, fast), fast)
    dynamic = Model('ledger-fixture-44', 'chat', 5003)
    positive(source, dynamic.id, (dynamic,), dynamic)
    # Literal IDs must win before suffix parsing. Conflicting protocol hints
    # and bounds distinguish the exact live row from the authorized base.
    for base, family in ((PINNED[1][0], 'chat'), (dynamic, 'responses')):
        literal = Model(base.id + '-high', family, 5021, ())
        positive(source, literal.id, (base, literal), literal)


def check(source):
    check_positive(source)
    # The exact typo is present in local/proxy allowlists and would be in both
    # catalogs. None can turn the still-reserved near miss into a lookup.
    for model, miss in PINNED:
        typo = Model(miss, model.family, model.cap)
        with FamilyFixture(source, miss, (model, typo), typo, replay=False, effort='') as fx:
            result, public = fx.run_ask()
            assert result.returncode != 0 and not result.stdout and result.stderr.strip(), (miss, result)
            assert not fx.trace and not public and fx.turns, (miss, fx.trace, len(public))


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: named OpenCode Go pinned families, scoped replay, literal precedence and typo boundaries')
