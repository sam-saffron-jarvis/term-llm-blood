#!/usr/bin/env python3
"""Offline tagged-route executable differential: tagged_parity.py ABS_BINARY go|previous|current.

Run identical scoped read journeys with and without a caller tag. Go needs
explicit one-session workspace consent; that is the only operator difference.
The previous baseline and candidate-specific gaps are versioned, not evergreen
constraints. No SDK sibling is copied and no request can be forwarded off-box.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, receipt
from opencode_fixture import _chunk
from test_model_switch_guardian import Chat
from test_grok_journey import ARGS, DISCOVERY, FixtureHandler, answer_events, egress_sink, read_events


CASES = (
    ('grok', 'grok-4.6', 'responses', ''),
    ('copilot', 'gpt-4.1', 'chat/completions', ''),
    ('copilot', 'gpt-5.4', 'responses', ''),
    ('grok', 'grok-4.6', 'responses', 'high'),
    ('copilot', 'gpt-5.4', 'responses', 'high'),
)
SDK_ERROR = {'event': 'error', 'message': 'could not launch the provider SDK adapter'}
SWITCH_ERROR = 'provider has no supported native switch route'
LIMIT = 431
PROMPT = 'Use read_file to inspect exactly line two of sample.txt, then reply.'


def content(value):
    if isinstance(value, str):
        return value
    assert all(part['type'] in {'text', 'input_text'} for part in value)
    return ''.join(part['text'] for part in value)


class Journey(Fixture):
    def __init__(self, binary, case, tag, sink, gap=''):
        super().__init__()
        self.source, self.sink, self.gap = binary, sink, gap
        self.provider, self.model, self.wire, self.effort = case
        self.selector = self.model + ('-' + self.effort if self.effort else '')
        self.allowed = list(dict.fromkeys((self.model, self.selector)))
        if gap == 'fast':
            self.allowed.append('fast')  # Exercise SDK admission, not the earlier allowlist denial.
        if gap == 'live rebind':
            self.allowed.append(self.model + '-high')
        self.name = 'lab-profile' if gap == 'alias' else self.provider
        self.tag = ('0123' if gap == 'ambiguous YAML tag' else 'Lab_1.west-2') if tag else ''
        run_id = uuid4().hex
        self.mount = '/scoped/' + run_id + '/nested/'
        self.post = ('POST', self.mount + self.wire)
        self.lookup = self.provider == 'copilot' or bool(self.effort)
        self.trace, self.bodies = [], []
        self.call_id = 'call_' + run_id
        self.parts = ('Current paired read: ', run_id)
        self.witness = 'private requested line ' + uuid4().hex
        self.unrequested = 'private omitted line ' + uuid4().hex
        self.original = self.unrequested + '\n' + self.witness + '\n'

    def _setup(self, root):
        super()._setup(root)
        self.token = 'sk-tlp-' + uuid4().hex + uuid4().hex
        self.bearer = self.token + ('.' + self.tag if self.tag else '')
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        self.cli = bindir / 'term-llm'
        shutil.copy2(self.source, self.cli)
        assert not self.cli.is_symlink() and not self.cli.samefile(self.source)
        self.only_cli()
        self.env.pop('TERM_LLM_CONFIG')  # Both CLIs discover the same XDG config.
        self.env.update(PATH=str(bindir), NO_COLOR='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        OPENCODE_CATALOG_BASE_URL=self.sink + '/blocked-public')
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.sink
        provider_select = f'  providers: [{self.name}]\n'
        options = f'    models: {json.dumps(self.allowed)}\n' if self.effort else ''
        extra = ''
        token = self.token
        if self.gap == 'fast':
            options += f'    fast_model: {self.model}\n'
        elif self.gap == 'mapped models':
            options = f'    models: [{{id: {self.model}, alias: fixture-model}}]\n'
        elif self.gap == 'exact URL':
            options += f'    url: {self.provider_url}/inactive-direct/exact\n'
        elif self.gap == 'direct exception':
            provider_select = f'  direct: [{self.name}]\n'
        elif self.gap == 'no selections':
            provider_select = '  providers: []\n'
        elif self.gap == 'file reference':
            token_file = root / 'caller-token'
            token_file.touch(mode=0o600, exist_ok=False)
            token_file.write_text(self.token + '\n', encoding='ascii')
            token = token_file.as_uri()
        elif self.gap == 'live rebind':
            extra = f'''  local:
    type: openai_compatible
    model: fixture-local
    base_url: {self.provider_url}/inactive-local
    api_key: local-fixture-only
'''
        tag = f'  tag: {self.tag}\n' if self.tag else ''
        self.config.write_text(f'''default_provider: {self.name}
provider_discovery: config
providers:
  {self.name}:
    type: {self.provider}
    model: {self.model}
    allowed_models: {json.dumps(self.allowed)}
    base_url: {self.provider_url}/inactive-direct
{options}{extra}proxy:
  url: {self.provider_url}
  token: "{token}"
{tag}{provider_select}''', encoding='utf-8')
        self.config.chmod(0o600)
        self.note = self.workspace / ARGS['path']
        self.note.write_text(self.original, encoding='utf-8')

    def only_cli(self):
        assert list(self.cli.parent.iterdir()) == [self.cli], 'SDK sibling must remain absent'

    def argv(self):
        selector = 'fast' if self.gap == 'fast' else self.selector
        return [str(self.cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--max-output-tokens', '500', '--tools', 'read_file',
                '-p', self.name + ':' + selector, PROMPT]

    def discovery(self):
        return {'revision': 1, 'providers': [{
            'id': self.name, 'family': 'inference', 'config': {'allowed_models': self.allowed},
            'routes': [{'name': self.name, 'profile': self.provider,
                        'local_prefix': self.mount, 'websocket': False}],
        }]}

    def catalog(self):
        row = {'id': self.model, 'api_backend': 'responses'}
        if self.provider == 'grok':
            row.update(max_completion_tokens=LIMIT, reasoning_efforts=[{'value': self.effort}])
        else:
            row.update(model_picker_enabled=True, vendor='OpenAI', supported_endpoints=['/' + self.wire],
                       capabilities={'type': 'chat', 'limits': {'max_prompt_tokens': 4096,
                                                                'max_output_tokens': LIMIT},
                                     'supports': {'reasoning_effort': [self.effort] if self.effort else []}})
        return {'data': [row]}

    def check_post(self, headers, body):
        index = len(self.bodies)
        assert index < 2, 'unexpected extra POST'
        assert headers.get_content_type() == 'application/json'
        assert headers.get_all('Accept') == ['text/event-stream']
        assert body['model'] == self.model and body['stream'] is True, 'wrong wire model or stream flag'
        assert body.get('tool_choice') == 'auto'
        raw = json.dumps(body)
        assert self.token not in raw and self.unrequested not in raw, 'non-inference material on wire'
        assert (self.witness in raw) == bool(index), 'file value absent or on wire before read'
        if self.wire == 'chat/completions':
            key = 'messages'
            assert 'input' not in body and 'reasoning_effort' not in body
            assert body['max_tokens'] == LIMIT
            tools = [tool['function'] for tool in body['tools']]
        else:
            key = 'input'
            assert 'messages' not in body and 'previous_response_id' not in body
            assert body['max_output_tokens'] == (LIMIT if self.lookup else 500)
            expected = {'summary': 'auto'} if self.provider == 'copilot' or self.effort else None
            if self.effort:
                expected['effort'] = self.effort
            assert body.get('reasoning') == expected, 'wrong Responses effort'
            session = body['prompt_cache_key']
            session_header = 'X-Grok-Session-Id' if self.provider == 'grok' else 'Session_id'
            assert session and headers.get_all(session_header) == [session]
            if index:
                assert session == self.bodies[0]['prompt_cache_key']
            if self.provider == 'grok':
                assert headers.get_all('X-Grok-Model-Override') == [self.model] and body['store'] is False
            tools = body['tools']
        [read] = [tool for tool in tools if tool['name'] == 'read_file']
        assert read['parameters']['properties']['path']['type'] == 'string'
        history = body[key]
        assert [content(row['content']) for row in history if row.get('role') == 'user'] == [PROMPT]
        if index and key == 'messages':
            assert history[:-2] == self.bodies[0][key]
            assert receipt(history, self.call_id, 'read_file', ARGS) == '2: ' + self.witness
        if index and key == 'input':
            assert history[:-3] == self.bodies[0][key]
            reasoning, call, output = history[-3:]
            assert reasoning['type'] == 'reasoning' and reasoning['encrypted_content'] == 'opaque_' + self.call_id
            assert call['type'] == 'function_call' and call['call_id'] == self.call_id
            assert call['name'] == 'read_file' and json.loads(call['arguments']) == ARGS
            assert output == {'type': 'function_call_output', 'call_id': self.call_id, 'output': '2: ' + self.witness}

    def stream(self, index):
        if self.wire == 'responses':
            rows = answer_events(self.parts) if index else read_events(self.call_id)
            if index:
                rows[-1]['response']['output'] = []  # Answer must come from preceding text deltas.
        elif index:
            rows = [_chunk({'role': 'assistant', 'content': self.parts[0]}),
                    _chunk({'content': self.parts[1]}), _chunk({}, 'stop')]
        else:
            args = json.dumps(ARGS)
            split = len(args) // 2
            rows = [_chunk({'role': 'assistant', 'tool_calls': [{'index': 0, 'id': self.call_id, 'type': 'function',
                    'function': {'name': 'read_file', 'arguments': args[:split]}}]}),
                    _chunk({'tool_calls': [{'index': 0, 'function': {'arguments': args[split:]}}]}),
                    _chunk({}, 'tool_calls')]
        chunks = []
        for row in rows:
            event = f'event: {row["type"]}\r\n' if self.wire == 'responses' else ''
            chunks.append((event + 'data: ' + json.dumps(row) + '\r\n\r\n').encode())
        return [*chunks, b'data: [DONE]\r\n\r\n']

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                call = self.command, self.path
                fx.trace.append(call)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'wrong scoped bearer'
                    assert not any(name in self.headers for name in ('X-Api-Key', 'Proxy-Authorization', 'Cookie'))
                    if call == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                    elif call == ('GET', fx.mount + 'models') and fx.lookup:
                        self.doc(200, fx.catalog())
                    else:
                        assert call == fx.post, 'wrong route (this fixture never forwards)'
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 1024 * 1024
                        body = json.loads(self.rfile.read(size))
                        fx.check_post(self.headers, body)
                        chunks = fx.stream(len(fx.bodies))
                        fx.bodies.append(body)
                        self.reply(200, 'text/event-stream', chunks)
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command}: {exc or type(exc).__name__}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = route

        return Peer


def go_read(fx):
    with Chat(fx.argv(), dict(fx.env, TERM='xterm-256color'), fx.workspace) as tty:
        try:
            tty.expect('Allow workspace access?', timeout=5)
            tty.expect('Allow this session', timeout=5)
        except AssertionError:
            raise AssertionError(('missing Go workspace consent', fx.trace, fx._errors)) from None
        assert len(fx.bodies) == 1 and str(fx.workspace).encode() in tty.output
        assert os.write(tty.fd, b'2') == 1
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            tty.read(min(deadline, time.monotonic() + 0.05))
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.status = status
                break
        assert tty.status is not None and os.waitstatus_to_exitcode(tty.status) == 0, (fx.trace, fx._errors)
        shown = tty.output.decode(errors='replace')
        assert ''.join(fx.parts) in shown, 'incomplete terminal text'
        return shown


def drive(binary, mode, case, *, tagged, gap=''):
    with egress_sink() as (sink, blocked), Journey(binary, case, tagged, sink, gap) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            if mode == 'go':
                shown = go_read(fx)
            else:
                run = subprocess.run(fx.argv(), env=fx.env, cwd=fx.workspace, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=12)
                shown = run.stdout + run.stderr
            hits = drain()
        fx.assert_clean()
        fx.only_cli()
        assert not blocked, 'unexpected public catalog or external fallback'
        assert not any(value in shown for value in (fx.token, fx.witness, fx.unrequested, 'opaque_' + fx.call_id))
        assert fx.note.read_text(encoding='utf-8') == fx.original
        if (mode == 'previous' and tagged) or gap:
            assert run.returncode == 1 and not run.stdout, (mode, gap, run.returncode)
            try:
                error = json.loads(run.stderr)
            except ValueError:
                raise AssertionError((mode, gap, 'expected a structured SDK adapter error')) from None
            assert error == SDK_ERROR, (mode, gap, 'unexpected error')
            assert not hits and not fx.trace and not fx.bodies
            result = 'SDK required before HTTP'
        else:
            expected = [('GET', DISCOVERY)]
            if fx.lookup:
                expected.append(('GET', fx.mount + 'models'))
            assert fx.trace == expected + [fx.post, fx.post], fx.trace
            assert len(fx.bodies) == 2 and hits and all(mask == 0x20 for mask in hits), 'missing real read'
            if mode != 'go':
                assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (run.returncode, run.stderr)
            steps = 'discovery + scoped models' if fx.lookup else 'discovery'
            result = (f'{steps} + 2 dynamic-mount POSTs; model={fx.model}; '
                      f'effort={fx.effort or "none"}; real read + paired receipt + SSE text')
            if mode == 'go':
                result += ' (one-session PTY consent)'
        print(f'OK {mode}: {fx.name}:{fx.selector} /{fx.wire} {gap or ("tagged" if tagged else "untagged")}: {result}')


def live_rebind(binary, case):
    with egress_sink() as (sink, blocked), Journey(binary, case, True, sink, 'live rebind') as fx:
        args = [str(fx.cli), 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'local:fixture-local']
        with Chat(args, dict(fx.env, TERM='xterm-256color'), fx.workspace) as tty:
            tty.expect('Type a message', idle_model='fixture-local', timeout=5)
            tty.send('/model ' + fx.name + ':' + fx.model)
            tty.expect(SWITCH_ERROR, timeout=5)
            tty.quit()
        # Same-key changes bypass the cross-provider validator. They must not
        # borrow the startup stream even if the alternate selector is permitted.
        args[-1] = fx.name + ':' + fx.model
        with Chat(args, dict(fx.env, TERM='xterm-256color'), fx.workspace) as tty:
            tty.expect('Type a message', idle_model=fx.model, timeout=5)
            tty.send('/model ' + args[-1] + '-high')
            tty.expect('Model: ' + args[-1] + '-high', timeout=5)
            tty.send('Do not reuse the scoped startup binding.')
            tty.expect(SDK_ERROR['message'], timeout=5)
            tty.quit()
        fx.only_cli()
        assert not blocked and not fx.trace, 'live rebind attempted HTTP'
        print(f'OK current: cross-provider and same-key rebinds for {fx.name}:{fx.model} remain gated before HTTP')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    for case in CASES:
        for tagged in (False, True):
            drive(args.binary, args.mode, case, tagged=tagged)
    if args.mode == 'current':
        # Release-specific SDK boundaries; follow-on waves may add these paths.
        for case in CASES[:2]:
            for gap in ('fast', 'mapped models', 'exact URL', 'direct exception', 'no selections',
                        'alias', 'file reference', 'ambiguous YAML tag'):
                drive(args.binary, args.mode, case, tagged=True, gap=gap)
            live_rebind(args.binary, case)


if __name__ == '__main__':
    main()
