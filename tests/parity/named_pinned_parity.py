#!/usr/bin/env python3
"""Offline pinned-route differential: named_pinned_parity.py ABS_BINARY go|previous|current.

Each case copies only the CLI and uses fresh private state and numeric loopback
peers. The same scoped config, prompts, and SSE scripts drive all modes. This
checks wire behavior and tool authorization offline, not a live service.
"""

import argparse
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import receipt as chat_receipt
from direct_protocols_parity import read_events as responses_read
from scoped_parity import check_public, public_origin
from scoped_effort_parity import PROTOCOLS, SDK_ERROR, SCOPED_MISS
from named_direct_parity import clone
import named_scoped_parity as named
from opencode_fixture import call, gcall, mcall
from test_model_switch_guardian import Chat
from test_grok_journey import FixtureHandler, egress_sink


FAMILY = 'opencode-go'
DISCOVERY = '/_proxy/client/v2/providers'
TOKEN = 'synthetic-proxy-caller'
DIRECT = 'synthetic-direct-only'
HEADER = 'synthetic-local-header'
NOTE = 'parity-note.txt'
ARGS = {'path': NOTE, 'start_line': 1, 'end_line': 1}
SIGNATURE = 'Zml4dHVyZQ=='


@dataclass(frozen=True)
class Case:
    protocol: str
    model: str
    read: bool = True

    @property
    def path(self):
        return PROTOCOLS[self.protocol][1].format(model=self.model)


CASES = (
    Case('chat', 'deepseek-v4.1-flash'),
    Case('responses', 'gpt-6-luna'),
    Case('gemini', 'gemini-4-argon'),
    Case('messages', 'claude-haiku-5-5'),
    Case('chat', 'future-fixture-44', read=False),
)


def policy_row(name, mount, allowed, route):
    return {'id': name, 'family': 'inference', 'config': {'type': FAMILY, 'allowed_models': allowed},
            'routes': [{'name': route, 'profile': FAMILY, 'local_prefix': mount + '/', 'websocket': False}]}


class Journey:
    def __init__(self, case, mode, boundary):
        self.case = case
        self.mode = mode
        self.boundary = boundary
        nonce = uuid4().hex
        self.name = f'workbench-{nonce[:8]}'
        self.wrong = self.name + '-alternate'
        self.mount = f'/scope/{nonce}/private'
        self.rows = [policy_row(FAMILY, '/canonical-trap', [case.model], 'canonical-advertisement'),
                     policy_row(self.wrong, '/other-trap', ['other-fixture-44'], 'other-advertisement'),
                     policy_row(self.name, self.mount, [case.model], 'selected-advertisement')]
        self.prompt = (f'Read only line 1 of {NOTE} via read_file.' if case.read else 'Check plain inference.')
        self.answer = f'Loopback {case.protocol} complete — {nonce}.'
        self.witness = 'synthetic witness 雪 ' + uuid4().hex
        self.hidden = 'unsolicited line café ' + uuid4().hex
        self.call_id = 'call_read_' + nonce
        self.calls, self.posts, self.errors = [], [], []
        self.turns = deque()
        if case.read:
            if case.protocol == 'responses':
                first = responses_read(ARGS)
                self.call_id = first[-1]['response']['output'][0]['call_id']
            else:
                encoder = {'chat': call, 'gemini': gcall, 'messages': mcall}[case.protocol]
                kwargs = {'signature': SIGNATURE} if case.protocol == 'gemini' else {}
                if case.protocol == 'chat':
                    kwargs['reasoning'] = 'Synthetic reasoning for the workspace read.'
                first = encoder('read_file', ARGS, self.call_id, **kwargs)
            self.turns.append(first)
        self.turns.append(PROTOCOLS[case.protocol][2](self.answer))
        self.num_turns = len(self.turns)

    def metadata(self, mirror):
        # Wrong npm at alias keys, and a decoy endpoint on the correct row:
        # only the family metadata may inform protocol; it cannot bind a URL.
        hint = {'chat': 'chat/completions', 'responses': 'responses', 'gemini': 'v1beta/models',
                'messages': 'messages'}[self.case.protocol]
        wrong_npm = PROTOCOLS['responses' if self.case.protocol == 'chat' else 'chat'][0]
        model = self.case.model
        decoy = {'npm': wrong_npm, 'models': {model: {'id': model}}}
        return {self.name: decoy, self.wrong: decoy,
                FAMILY: {'npm': wrong_npm, 'models': {model: {
                    'id': model, 'provider': {'npm': wrong_npm, 'endpoint': mirror + '/metadata-endpoint-trap/' + hint},
                    'limit': {'output': 4096},
                    'reasoning_options': [{'type': 'effort', 'values': ['low', 'medium', 'high']}],
                }}}}

    def configure(self, config, origin):
        text = [f'default_provider: {self.name}', 'provider_discovery: config', 'providers:']
        for row in self.rows:
            name = row['id']
            allowed = row['config']['allowed_models']
            text.extend((f'  {name}:', f'    type: {FAMILY}', f'    model: {allowed[0]}',
                         f'    allowed_models: {json.dumps(allowed)}',
                         f'    api_key: {DIRECT}', f'    base_url: {origin}/direct-trap/{name}',
                         '    headers:', f'      X-Local-Only: {HEADER}'))
            if name == self.name and self.boundary == 'structured mapping':
                text.append(f'    models: [{{id: {allowed[0]}, alias: mapped}}]')
        text.extend(('proxy:', f'  url: "{origin}"', f'  token: {TOKEN}',
                     '  providers: ' + json.dumps([row['id'] for row in self.rows])))
        config.write_text('\n'.join(text) + '\n', encoding='utf-8')
        config.chmod(0o600)

    @contextmanager
    def peer(self):
        journey = self

        class Peer(FixtureHandler):
            def handle_request(self):
                op = self.command, self.path
                journey.calls.append(op)
                try:
                    assert all(s not in str(self.headers) for s in (DIRECT, HEADER)), 'direct headers leaked'
                    if self.command == 'GET':
                        assert self.headers.get_all('Authorization') == ['Bearer ' + TOKEN], 'scoped GET auth'
                        assert not self.headers.get('Content-Length') and not self.headers.get('Transfer-Encoding')
                    if op == ('GET', DISCOVERY):
                        self.doc(200, {'revision': 1, 'providers': journey.rows})
                    elif op == ('GET', journey.mount + '/models'):
                        assert self.headers.get('X-OpenCode-Client') == 'term-llm'
                        assert self.headers.get('X-OpenCode-Session', '').strip(), 'scoped lookup session'
                        model = 'other-fixture-44' if journey.boundary == 'public only' else journey.case.model
                        self.doc(200, {'data': [{'id': model}]})
                    elif op == ('POST', journey.mount + journey.case.path) and not journey.boundary:
                        assert journey.turns, 'unexpected extra POST'
                        length = int(self.headers.get('Content-Length', '0'))
                        assert 0 < length <= 512 * 1024, 'unbounded request'
                        body = json.loads(self.rfile.read(length))
                        journey.check_post(self.headers, body)
                        journey.posts.append((self.headers['X-OpenCode-Session'], body))
                        events = journey.turns.popleft()
                        chunks = []
                        protocol = journey.case.protocol
                        for event in events:
                            prefix = f'event: {event["type"]}\n' if protocol in ('messages', 'responses') else ''
                            chunks.append(f'{prefix}data: {json.dumps(event)}\n\n'.encode())
                        if protocol in ('chat', 'responses'):
                            chunks.append(b'data: [DONE]\n\n')
                        self.reply(200, 'text/event-stream', chunks)
                    else:
                        raise AssertionError('wrong mount or unexpected inference')
                except (AssertionError, KeyError, ValueError, TypeError, IndexError) as exc:
                    journey.errors.append((op, str(exc)))
                    self.deny()

            do_GET = do_POST = do_HEAD = do_CONNECT = do_PUT = do_PATCH = do_DELETE = handle_request

        with ThreadingHTTPServer(('127.0.0.1', 0), Peer) as server:
            worker = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
            worker.start()
            try:
                yield f'http://127.0.0.1:{server.server_port}'
            finally:
                server.shutdown()
                worker.join(timeout=2)
                assert not worker.is_alive()

    def check_post(self, headers, body):
        protocol = self.case.protocol
        for field in ('Authorization', 'X-Api-Key', 'X-Goog-Api-Key'):
            value = headers.get_all(field)
            if field == 'X-Api-Key' and protocol == 'messages':
                assert value == [TOKEN] and headers.get('Anthropic-Version'), 'Messages auth'
            elif field == 'Authorization' and protocol != 'messages':
                assert value == ['Bearer ' + TOKEN], 'scoped inference auth'
            elif field == 'X-Goog-Api-Key' and protocol == 'gemini':
                assert value == [TOKEN], 'Gemini auth'
            else:
                # A Messages transport may include the scoped Bearer alongside x-api-key.
                assert value is None or (field == 'Authorization' and value == ['Bearer ' + TOKEN])
        assert headers.get_content_type() == 'application/json'
        assert headers.get('X-OpenCode-Client') == 'term-llm'
        assert headers.get('X-OpenCode-Session', '').strip(), 'scoped inference session'
        payload = json.dumps(body, ensure_ascii=False)
        assert not any(s in payload for s in (TOKEN, DIRECT, HEADER, self.hidden)), 'private data in payload'
        if protocol == 'gemini':
            assert 'model' not in body  # exact model is checked in the request URL
            texts = [part['text'] for msg in body['contents'] if msg.get('role') == 'user'
                     for part in msg['parts'] if 'text' in part]
            tools = [item['name'] for group in body.get('tools', []) for item in group.get('functionDeclarations', [])]
        else:
            assert body['model'] == self.case.model and body['stream'] is True, 'wrong wire model'
            field = 'input' if protocol == 'responses' else 'messages'
            texts = []
            for msg in body[field]:
                if msg.get('role') == 'user':
                    value = msg['content']
                    texts.extend([value] if isinstance(value, str) else [p['text'] for p in value if 'text' in p])
            tools = [item['function']['name'] if protocol == 'chat' else item['name'] for item in body.get('tools') or []]
            if protocol == 'responses':
                assert body['store'] is False and 'previous_response_id' not in body
            if protocol == 'messages':
                assert body['max_tokens'] == 4096 and body['thinking']['type'] == 'adaptive', 'Haiku metadata'
        assert texts == [self.prompt], 'unexpected user message'
        expected = ['read_file']
        if self.mode == 'go':
            expected.append('manage_workspace')
        assert sorted(tools) == sorted(expected), ('unexpected tool offer', tools)
        if not self.posts:
            assert self.witness not in payload, 'file content before tool grant'
            return
        assert headers['X-OpenCode-Session'] == self.posts[0][0], 'tool continuation changed session'
        assert self.read_receipt(protocol, body).rstrip('\n') == f'1: {self.witness}', 'wrong file receipt'

    def read_receipt(self, protocol, body):
        ident = self.call_id
        if protocol == 'chat':
            return chat_receipt(body['messages'], ident, 'read_file', ARGS)
        if protocol == 'responses':
            invoke, result = body['input'][-2:]
            assert invoke['name'] == 'read_file' and json.loads(invoke['arguments']) == ARGS
            assert invoke['call_id'] == result['call_id'] == ident and result['type'] == 'function_call_output'
            return result['output']
        if protocol == 'messages':
            invoke, result = [m['content'][-1] for m in body['messages'][-2:]]
            assert invoke['name'] == 'read_file' and invoke['input'] == ARGS
            assert invoke['id'] == result['tool_use_id'] == ident and result['type'] == 'tool_result'
            value = result['content']
            return value if isinstance(value, str) else ''.join(part['text'] for part in value)
        invoke, result = [m['parts'][-1] for m in body['contents'][-2:]]
        fn, out = invoke['functionCall'], result['functionResponse']
        assert fn['name'] == out['name'] == 'read_file' and fn['args'] == ARGS
        assert fn['id'] == out['id'] == ident and invoke['thoughtSignature'] == SIGNATURE
        return out['response']['output']

    def go_interactive(self, argv, env, work, effects):
        # Go offers its workspace manager in addition to read_file. Consent to
        # this disposable directory for one session, never persist the grant.
        with Chat(argv, dict(env, TERM='xterm-256color'), work) as tty:
            try:
                tty.expect('Allow workspace access?', timeout=5)
                tty.expect('Allow this session', timeout=5)
            except AssertionError:
                raise AssertionError(('Go workspace consent missing', self.calls, self.errors,
                                      bytes(tty.output)[-500:])) from None
            assert str(work).encode() in tty.output and len(self.posts) == 1
            assert not effects(), 'Go opened the file before workspace consent'
            assert os.write(tty.fd, b'2') == 1
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                tty.read(min(deadline, time.monotonic() + .05))
                pid, status = os.waitpid(tty.pid, os.WNOHANG)
                if pid:
                    tty.status = status
                    while tty.read(time.monotonic()):
                        pass
                    return subprocess.CompletedProcess(argv, os.waitstatus_to_exitcode(status),
                                                       tty.output.decode('utf-8', errors='replace'), '')
            raise AssertionError('Go ask did not exit after session-only workspace approval')


def drive(binary, mode, case, boundary=''):
    fx = Journey(case, mode, boundary)
    metadata = {}
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            egress_sink() as (sink, blocked), public_origin(metadata) as (mirror, public), fx.peer() as url:
        cli, env, config, work = clone(Path(directory), binary, sink)
        env['OPENCODE_CATALOG_BASE_URL'] = mirror
        fx.configure(config, url)
        metadata.update(fx.metadata(mirror))
        note = work / NOTE
        original = f'{fx.witness}\n{fx.hidden}\n'
        note.write_text(original, encoding='utf-8')
        binding = fx.wrong if boundary == 'wrong profile' else fx.name
        argv = [str(cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--tools', 'read_file',
                '-p', f'{binding}:{case.model}', fx.prompt]
        with watch_effect(note, opens=True) as effects:
            if mode == 'go' and case.read and not boundary:
                result = fx.go_interactive(argv, env, work, effects)
            else:
                result = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                        text=True, capture_output=True, timeout=9)
            hits = effects()
        output = result.stdout + result.stderr
        assert not any(s in output for s in (TOKEN, DIRECT, HEADER, fx.witness, fx.hidden)), 'private CLI output'
        assert not blocked and not fx.errors, (blocked, fx.errors)
        assert list(cli.parent.iterdir()) == [cli]
        assert note.read_text(encoding='utf-8') == original
        discovery = [('GET', DISCOVERY)]
        scoped = discovery + [('GET', fx.mount + '/models')]
        needs_sdk = boundary in ('structured mapping', 'reserved typo') or (mode == 'previous' and case.read and not boundary)
        if needs_sdk:
            assert result.returncode == 1 and not result.stdout, result
            assert json.loads(result.stderr) == SDK_ERROR, result.stderr
            assert not (fx.calls or public or hits) and len(fx.turns) == fx.num_turns
            print(f'OK {mode} {boundary or case.model}: missing SDK before fixture HTTP')
        elif boundary == 'wrong profile':
            assert result.returncode != 0 and not result.stdout, result
            expected = 'not allowed' if mode == 'go' else 'model is not in provider allowed_models'
            assert expected in result.stderr.lower(), result.stderr
            expected_trace = discovery if mode == 'go' else []
            assert fx.calls == expected_trace and not public and not hits, fx.calls
            assert len(fx.turns) == fx.num_turns
            observed = 'discovery only' if expected_trace else 'no HTTP'
            print(f'OK {mode} {case.model} wrong profile: local denial; {observed}')
        elif boundary == 'public only':
            assert result.returncode == 1 and not result.stdout, result
            assert json.loads(result.stderr) == SCOPED_MISS, result.stderr
            assert fx.calls == scoped and not hits, fx.calls
            assert len(fx.turns) == fx.num_turns
            # Native lookup can reject after the scoped response alone; if it
            # fetched metadata, the public request still may not carry identity.
            if public:
                check_public(public, TOKEN)
            print('OK current public-only exact model: not granted by metadata; no inference')
        else:
            assert fx.calls == scoped + [('POST', fx.mount + case.path)] * fx.num_turns, (fx.calls, result)
            final = result.stdout.strip().splitlines() if mode == 'go' and case.read else [result.stdout.strip()]
            assert result.returncode == 0 and final[-1:] == [fx.answer], result
            assert not fx.turns and len(fx.posts) == fx.num_turns
            assert bool(hits) == case.read and all(event == 0x20 for event in hits), hits
            check_public(public, TOKEN)
            assert all(s not in str(public[0][2]) for s in (DIRECT, HEADER, fx.prompt, fx.witness))
            replay = '; scoped read receipt verified' if case.read else '; plain compatibility control'
            print(f'OK {mode} {case.model}: {fx.num_turns} POST {case.path}; exact model and final text{replay}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, metavar='ABS_BINARY')
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an existing absolute executable path')
    for case in CASES:
        drive(args.binary, args.mode, case)
    # On the older CLI only plain dynamic inference reaches local policy.
    drive(args.binary, args.mode, CASES[-1], 'wrong profile')
    if args.mode != 'previous':
        drive(args.binary, args.mode, CASES[0], 'wrong profile')
    if args.mode == 'current':
        drive(args.binary, args.mode, CASES[0], 'public only')
        # Release-specific SDK gaps: durable route/permission tests must not
        # require the implementation to stay incapable in later versions.
        drive(args.binary, args.mode, CASES[1], 'structured mapping')
        drive(args.binary, args.mode, Case('chat', 'deepseek-v4.1-flashh'), 'reserved typo')
        # Only candidate mode asserts which otherwise authorized live switches
        # this release lacks. The original startup binding must still stream.
        profiles = (named.Profile('pin-lab', '/fixture/pins', 'deepseek-v4.1-flash',
                                  'chat/completions', other=(named.ALT_MODEL,)),
                    named.Profile('luna-lab', '/fixture/luna', 'gpt-6-luna', 'responses', effort='high'))
        named.launch_only(args.binary, profiles)
        for gap in ('HTTP file-token reference', 'canonical selection only', 'other alias only',
                    'empty selection without a custom base', 'direct alias', 'direct profile'):
            named.drive(args.binary, args.mode, profiles, profiles[1], gap)


if __name__ == '__main__':
    main()
