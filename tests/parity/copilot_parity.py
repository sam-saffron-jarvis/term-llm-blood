#!/usr/bin/env python3
"""Scoped Copilot differential: copilot_parity.py ABS_BINARY go|previous|current.

Same v2 loopback discovery, model catalog, ask flags, checked requests and
streamed answer in all modes. The Go and current-build comparators also run an actual
read_file continuation on both protocols. Never contacts a live provider.
Version-specific SDK-only assertions belong in the mandatory current mode here,
not in an evergreen test_*.py.
"""

import argparse
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from opencode_fixture import _chunk
from test_model_switch_guardian import Chat
from test_grok_journey import FixtureHandler, answer_events, egress_sink, read_events, ARGS


DISCOVERY = '/_proxy/client/v2/providers'
CASES = (('gpt-4.1', 'chat/completions'), ('gpt-5.4', 'responses'))
SYSTEM = 'Synthetic scoped Copilot fixture instructions.'
LIMIT = 317
SDK_ERROR = {'event': 'error', 'message': 'could not launch the provider SDK adapter'}
COPILOT_HEADERS = {
    'User-Agent': 'GitHubCopilotChat/0.35.0',
    'Copilot-Integration-Id': 'vscode-chat',
    'Editor-Version': 'vscode/1.107.0',
    'Editor-Plugin-Version': 'copilot-chat/0.35.0',
    'Openai-Intent': 'conversation-panel',
    'X-Github-Api-Version': '2026-08-01',
}


def text(content):
    if isinstance(content, str):
        return content
    assert isinstance(content, list) and all(part.get('type') in {'text', 'input_text'} for part in content)
    return ''.join(part['text'] for part in content)


class Journey:
    def __init__(self, model, wire, tool, mode):
        ident = uuid4().hex
        self.model, self.wire, self.tool, self.mode = model, wire, tool, mode
        self.mount = '/fixture/' + ident + '/nested/scoped/'
        self.token = 'synthetic-proxy-' + ident
        self.call_id = 'call_' + ident
        self.trace, self.bodies, self.errors = [], [], []
        self.hidden, self.read_value = 'unread-' + uuid4().hex, 'private-slice-' + uuid4().hex
        self.parts = ('Scoped Copilot ', 'loopback verified.')
        self.answer = ''.join(self.parts)
        self.prompt = ('Read only line two of sample.txt.' if tool else 'Check the scoped Copilot loopback journey.')

    def catalog(self):
        # Both cases use the same non-routing field values. Endpoint choice is
        # proven by the scoped catalog and route assertions, not api_backend.
        return {'data': [{
            'id': self.model, 'api_backend': 'responses', 'model_picker_enabled': True, 'vendor': 'OpenAI',
            'capabilities': {'type': 'chat', 'limits': {'max_prompt_tokens': 4096, 'max_output_tokens': LIMIT}},
            'supported_endpoints': ['/' + self.wire],
        }]}

    def stream(self, index):
        tool = self.tool and not index
        if self.wire == 'responses':
            rows = read_events(self.call_id) if tool else answer_events(self.parts)
        elif tool:
            arguments = json.dumps(ARGS)
            split = arguments.index('sample') + 2
            rows = [
                _chunk({'role': 'assistant', 'tool_calls': [dict(index=0, id=self.call_id, type='function',
                        function=dict(name='read_file', arguments=arguments[:split]))]}),
                _chunk({'tool_calls': [dict(index=0, function=dict(arguments=arguments[split:]))]}),
                _chunk({}, 'tool_calls'),
            ]
        else:
            rows = [_chunk({'role': 'assistant', 'content': self.parts[0]}),
                    _chunk({'content': self.parts[1]}), _chunk({}, 'stop')]
        if not tool and self.wire == 'responses':
            # The final event cannot manufacture a correct answer in the
            # absence of both preceding text deltas.
            rows[-1]['response']['output'] = []
        chunks = []
        for row in rows:
            event = f'event: {row["type"]}\r\n' if self.wire == 'responses' else ''
            chunks.append((event + 'data: ' + json.dumps(row) + '\r\n\r\n').encode())
        return [*chunks, b'data: [DONE]\r\n\r\n']

    def validate(self, headers, body, index):
        assert headers.get('Copilot-Vision-Request') == 'true', 'missing vision marker'
        assert headers.get('X-Term-Llm-Proxy-App') == 'term-llm', 'missing attribution'
        assert headers.get('Accept') == 'text/event-stream', 'wrong stream Accept'
        assert headers.get_content_type() == 'application/json', 'wrong request Content-Type'
        assert body['model'] == self.model and body['stream'] is True, 'wrong model or stream flag'
        raw = json.dumps(body)
        assert self.token not in raw and self.hidden not in raw, 'secret or omitted file line on wire'
        assert (self.read_value in raw) == bool(index), 'file witness absent or arrived before the read'
        if self.wire == 'chat/completions':
            assert 'input' not in body and body['max_tokens'] == LIMIT, 'wrong Chat shape or output clamp'
            assert body['stream_options'] == {'include_usage': True}, 'wrong Chat usage settings'
            assert not body.get('reasoning_effort'), 'unexpected Chat effort'
            history = body['messages']
            assert [text(row['content']) for row in history if row.get('role') == 'system'] == [SYSTEM]
        else:
            assert 'messages' not in body and body['max_output_tokens'] == LIMIT, 'wrong Responses shape or output clamp'
            assert {'store', 'previous_response_id', 'session_id', 'instructions'}.isdisjoint(body), 'wrong Responses fields'
            cache_key = body['prompt_cache_key']
            assert isinstance(cache_key, str) and cache_key and headers.get_all('Session_id') == [cache_key], \
                'wrong Responses cache key or session header'
            if index:
                assert cache_key == self.bodies[0]['prompt_cache_key'], 'continuation replaced the cache key'
            assert body['reasoning'] == {'summary': 'auto'}, 'wrong Responses reasoning settings'
            assert body['include'] == ['reasoning.encrypted_content'], 'wrong Responses include'
            history = body['input']
            assert any(SYSTEM in text(row['content']) for row in history if row.get('role') == 'developer'), \
                'missing Responses system request'
        assert [text(row['content']) for row in history if row.get('role') == 'user'] == [self.prompt]
        assert body['parallel_tool_calls'] is True, 'missing ask batch capability'
        assert body.get('tool_choice') == ('auto' if self.tool else None), 'unexpected tool choice'
        tools = body.get('tools') or []
        if self.tool:
            funcs = [tool['function'] if self.wire == 'chat/completions' else tool for tool in tools]
            read, = [fn for fn in funcs if fn['name'] == 'read_file']
            assert read['parameters']['properties']['path']['type'] == 'string', 'read_file schema missing'
            expected = ['manage_workspace', 'read_file'] if self.mode == 'go' else ['read_file']
            assert sorted(fn['name'] for fn in funcs) == expected, 'unexpected tools'
        else:
            assert not tools, 'unexpected tools on the plain request'
        if not index:
            return
        assert index == 1 and self.tool, 'extra POST'
        if self.wire == 'chat/completions':
            assistant, result = history[-2:]
            call, = assistant['tool_calls']
            assert assistant['role'] == 'assistant' and call['id'] == self.call_id
            assert call['function']['name'] == 'read_file' and json.loads(call['function']['arguments']) == ARGS
            assert result['role'] == 'tool' and result['tool_call_id'] == self.call_id
            assert text(result['content']) == '2: ' + self.read_value
            assert history[:-2] == self.bodies[0]['messages'], 'original Chat request lost'
        else:
            reasoning, call, result = history[-3:]
            assert reasoning['type'] == 'reasoning' and reasoning['encrypted_content'] == 'opaque_' + self.call_id
            assert call['type'] == 'function_call' and call['call_id'] == self.call_id
            assert call['name'] == 'read_file' and json.loads(call['arguments']) == ARGS
            assert result == {'type': 'function_call_output', 'call_id': self.call_id, 'output': '2: ' + self.read_value}
            assert history[:-3] == self.bodies[0]['input'], 'original Responses request lost'

    @contextmanager
    def serve(self):
        fixture = self

        class Handler(FixtureHandler):
            def route(self):
                call = self.command, self.path
                fixture.trace.append(call)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fixture.token], 'wrong scoped auth'
                    assert not any(name in self.headers for name in ('Cookie', 'Proxy-Authorization', 'X-Api-Key'))
                    if call == ('GET', DISCOVERY):
                        self.doc(200, {'revision': 1, 'providers': [{
                            'id': 'copilot', 'family': 'inference', 'config': {'allowed_models': [fixture.model]},
                            'routes': [{'name': 'copilot', 'profile': 'copilot', 'local_prefix': fixture.mount,
                                        'websocket': False}],
                        }]})
                        return
                    assert {key: self.headers.get(key) for key in COPILOT_HEADERS} == COPILOT_HEADERS, 'wrong Copilot headers'
                    if call == ('GET', fixture.mount + 'models'):
                        assert self.headers.get_all('Accept') == ['application/json']
                        assert 'Copilot-Vision-Request' not in self.headers and 'Session_id' not in self.headers
                        self.doc(200, fixture.catalog())
                        return
                    assert call == ('POST', fixture.mount + fixture.wire), 'not the catalog-selected endpoint'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024, 'invalid POST length'
                    body = json.loads(self.rfile.read(size))
                    index = len(fixture.bodies)
                    fixture.validate(self.headers, body, index)
                    fixture.bodies.append(body)
                    self.reply(200, 'text/event-stream', fixture.stream(index))
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fixture.errors.append((call, str(exc) or type(exc).__name__))
                    self.doc(422, {'error': 'fixture request did not match'})

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = do_DELETE = route

        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.025,), daemon=True)
            thread.start()
            try:
                yield f'http://127.0.0.1:{server.server_port}'
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def configure(self, root, binary, url, sink, provider_extra='', proxy_selection='providers: [copilot]',
                  other_provider=''):
        bindir = root / 'bin'
        bindir.mkdir(mode=0o700)
        cli = bindir / 'term-llm'
        shutil.copy2(binary, cli)
        assert list(bindir.iterdir()) == [cli] and not cli.is_symlink() and not cli.samefile(binary)
        env = dict(PATH=str(bindir), TERM='dumb', NO_COLOR='1', LANG='C.UTF-8', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1', OPENCODE_CATALOG_BASE_URL=sink + '/public')
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME',
                    'XDG_STATE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
            store = root / key.lower()
            store.mkdir(mode=0o700)
            env[key] = str(store)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = sink
        env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1'
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)
        config.write_text(f'''default_provider: copilot
provider_discovery: config
providers:
  copilot:
    model: {self.model}
    allowed_models: [{self.model}]
{provider_extra}{other_provider}proxy:
  url: {url}
  token: {self.token}
  {proxy_selection}
''', encoding='utf-8')
        config.chmod(0o600)
        argv = [str(cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none', '--approval', 'prompt',
                '--system-message', SYSTEM, '--max-output-tokens', '500', *(['--tools', 'read_file'] if self.tool else []),
                '-p', 'copilot:' + self.model, self.prompt]
        workspace = root / 'work'
        workspace.mkdir(mode=0o700)
        return argv, env, workspace


def go_read(argv, env, workspace, fixture):
    # Go's interactive workspace guard requires explicit consent. It may
    # advertise manage_workspace alongside the requested read_file; we invoke
    # only read_file and never write any persistent approval or user config.
    with Chat(argv, dict(env, TERM='xterm-256color'), workspace) as tty:
        try:
            tty.expect('Allow workspace access?', timeout=5)
            tty.expect('Allow this session', timeout=5)
        except AssertionError:
            raise AssertionError(('missing Go workspace consent', fixture.trace, fixture.errors,
                                  bytes(tty.output)[-600:])) from None
        assert str(workspace).encode() in tty.output and len(fixture.bodies) == 1
        assert os.write(tty.fd, b'2') == 1
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            tty.read(min(deadline, time.monotonic() + 0.05))
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.status = status
                break
        assert tty.status is not None, 'Go ask did not exit after one-session approval'
        assert os.waitstatus_to_exitcode(tty.status) == 0 and fixture.answer.encode() in tty.output, (
            fixture.trace, fixture.errors, bytes(tty.output)[-600:])
        assert fixture.token.encode() not in tty.output


def check_sdk(result, fixture):
    assert result.returncode == 1 and not result.stdout and not fixture.trace, (
        fixture.trace, fixture.errors, result.returncode, result.stdout, result.stderr)
    assert json.loads(result.stderr) == SDK_ERROR, result.stderr


def drive(binary, mode, model, wire, *, tool=False, gap=None):
    fixture = Journey(model, wire, tool, mode)
    with tempfile.TemporaryDirectory(prefix='parity-') as directory, \
            egress_sink() as (sink, blocked), fixture.serve() as url:
        kwargs = gap(url) if gap else {}
        argv, env, workspace = fixture.configure(Path(directory), binary, url, sink, **kwargs)
        note = workspace / ARGS['path']
        original = f'{fixture.hidden}\n{fixture.read_value}\n'
        note.write_text(original, encoding='utf-8')
        with watch_effect(note, opens=True) as drain:
            if mode == 'go' and tool:
                go_read(argv, env, workspace, fixture)
                result = None
            else:
                result = subprocess.run(argv, env=env, cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True,
                                        text=True, timeout=12)
            hits = drain()
        assert not blocked, ('unexpected public catalog or external fallback', blocked)
        if mode == 'previous' or gap:
            check_sdk(result, fixture)
            assert not hits
        else:
            assert not fixture.errors, fixture.errors
            if result:
                assert result.returncode == 0 and result.stdout.strip() == fixture.answer, (
                    fixture.trace, result.returncode, result.stdout, result.stderr)
                assert not any(value in result.stdout + result.stderr for value in
                               (fixture.token, fixture.hidden, fixture.read_value, 'opaque_' + fixture.call_id))
            assert fixture.trace == [('GET', DISCOVERY), ('GET', fixture.mount + 'models')] + [
                ('POST', fixture.mount + wire)] * (2 if tool else 1), fixture.trace
            assert len(fixture.bodies) == (2 if tool else 1)
            if tool:
                assert hits and all(mask == 0x20 for mask in hits), 'expected real read and no file writes'
            else:
                assert not hits, 'plain ask unexpectedly opened the file'
        assert note.read_text(encoding='utf-8') == original
        assert list(Path(argv[0]).parent.iterdir()) == [Path(argv[0])], 'SDK sibling must remain absent'
        if not gap:
            evidence = 'SDK required; no HTTP' if mode == 'previous' else (
                'GET discovery, GET scoped models, checked POST' + (' x2 + actual read receipt' if tool else '')
                + ', final SSE text' + (' (explicit PTY consent)' if mode == 'go' and tool else ''))
            print(f'OK {mode}: {model} /{wire} {"read" if tool else "ask"}: {evidence}')


def candidate_rebind(binary):
    model, wire = CASES[0]
    fixture = Journey(model, wire, False, 'current')
    with tempfile.TemporaryDirectory(prefix='switch-') as directory, \
            egress_sink() as (sink, blocked), fixture.serve() as url:
        other = f"""  other:
    type: openai_compatible
    model: synthetic-local
    base_url: {url}/other/v1
    api_key: synthetic-local-only
"""
        argv, env, workspace = fixture.configure(Path(directory), binary, url, sink, other_provider=other)
        argv = [argv[0], 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'other:synthetic-local']
        with Chat(argv, dict(env, TERM='xterm-256color'), workspace) as tty:
            tty.expect('Type a message', idle_model='synthetic-local', timeout=5)
            tty.send('/model copilot:' + model)
            tty.expect('provider has no supported native switch route', timeout=5)
            tty.quit()
        assert not fixture.trace and not blocked, (fixture.trace, blocked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    for model, wire in CASES:
        for tool in (False, True):
            drive(args.binary, args.mode, model, wire, tool=tool)
    if args.mode == 'current':
        model, wire = CASES[0]
        gaps = (
            ('proxy exemption', lambda url: {'proxy_selection': 'direct: [copilot]'}),
            ('exact provider URL', lambda url: {'provider_extra': f'    url: {url}/exact-url-trap\n'}),
            ('configured reasoning mode', lambda url: {'provider_extra': '    reasoning: disabled\n'}),
            ('mapped models', lambda url: {'provider_extra': f'    models: [{{id: {model}, alias: mapped}}]\n'}),
            ('header references', lambda url: {'provider_extra': '    headers:\n      X-Fixture: "${COPILOT_TEST_HEADER}"\n'}),
            ('tagged caller', lambda url: {'proxy_selection': 'providers: [copilot]\n  tag: parity'}),
        )
        for label, gap in gaps:
            try:
                drive(args.binary, args.mode, model, wire, gap=gap)
            except AssertionError as exc:
                raise AssertionError(f'current SDK gap {label}: {exc}') from exc
        candidate_rebind(args.binary)
        print('OK current scope: ' + ', '.join(label for label, _ in gaps)
              + ' require SDK; cross-provider Copilot rebind rejected before HTTP')


if __name__ == '__main__':
    main()
