#!/usr/bin/env python3
"""Offline executable comparison: named_openai_parity.py ABS_BINARY go|previous|current.

All modes use the same Go YAML, exact selectors, workspace read and scripted
Responses events. Only the CLI is copied. The model, mount and paired tool
receipt are verified on the wire; this says nothing about any live service.
"""

import argparse
from contextlib import contextmanager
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
from direct_protocols_parity import CALL, read_events
from scoped_effort_parity import SDK_ERROR
from named_direct_parity import clone
from opencode_fixture import resp
from test_model_switch_guardian import Chat
from test_grok_journey import FixtureHandler, egress_sink


DISCOVERY = '/_proxy/client/v2/providers'
FAMILY = 'openai'
MODEL = 'gpt-5.4'
OTHER_MODEL = 'gpt-5.2'
TOKEN = 'synthetic-untagged-token'
TAG = 'offline-lab'
TAGGABLE = 'sk-tlp-' + '0123456789abcdef' * 4
DIRECT_KEY = 'synthetic-direct-key'
DIRECT_HEADER = 'synthetic-direct-header'
NOTE = 'parity-note.txt'
ARGS = {'path': NOTE, 'start_line': 1, 'end_line': 1}
PROMPT = f'Read only line 1 of {NOTE} with read_file.'


class Journey:
    def __init__(self, profile, *, tagged=False, gap=None):
        nonce = uuid4().hex
        self.alias = 'research-' + nonce[:8]
        self.alternate = self.alias + '-alt'
        self.models = {FAMILY: MODEL, self.alias: MODEL, self.alternate: OTHER_MODEL}
        self.mounts = {name: f'/fixture/{nonce}/{slot}'
                       for slot, name in enumerate(self.models, 1)}
        self.name = {'canonical': FAMILY, 'named': self.alias, 'alternate': self.alternate}[profile]
        self.profile = profile
        self.model = self.models[self.name]
        self.mount = self.mounts[self.name]
        self.tagged = tagged
        self.token = TAGGABLE if tagged else TOKEN
        self.bearer = 'Bearer ' + self.token + ('.' + TAG if tagged else '')
        self.gap = gap
        self.witness = 'private file witness 雪 ' + uuid4().hex
        self.hidden = 'out-of-range line café ' + uuid4().hex
        self.answer = 'Verified current-build read: ' + nonce
        self.calls, self.issues, self.posts = [], [], []

    def configure(self, config, url):
        text = [f'default_provider: {self.alias}', 'provider_discovery: config', 'providers:']
        for name, model in self.models.items():
            text += [f'  {name}:', f'    type: {FAMILY}', f'    model: {model}',
                     f'    allowed_models: [{model}]', '    use_previous_response_id: false',
                     f'    base_url: "{url}/direct-trap/{name}"',
                     f'    api_key: {DIRECT_KEY}', f'    headers: {{X-Direct-Only: {DIRECT_HEADER}}}']
            if name == self.name and self.gap:
                text.append('    ' + self.gap)
        text += ['proxy:', f'  url: "{url}"', f'  token: {self.token}']
        if self.tagged:
            text.append('  tag: ' + TAG)
        text.append('  providers: ' + json.dumps(list(self.models)))
        config.write_text('\n'.join(text) + '\n', encoding='utf-8')
        config.chmod(0o600)

    def discovery(self):
        # A canonical decoy and another alias of the same provider type are
        # present at different mounts. Route names also differ from aliases.
        return {'revision': 1, 'providers': [
            {'id': name, 'family': 'inference', 'config': {'allowed_models': [model]},
             'routes': [{'name': f'fixture-http-{i}', 'profile': FAMILY,
                         'local_prefix': self.mounts[name] + '/', 'websocket': False}]}
            for i, (name, model) in enumerate(self.models.items(), 1)
        ]}

    @contextmanager
    def peer(self, mode):
        journey = self

        class Peer(FixtureHandler):
            def handle_request(self):
                op = self.command, self.path
                journey.calls.append(op)
                try:
                    assert self.headers.get_all('Authorization') == [journey.bearer], 'wrong scoped auth'
                    assert not self.headers.get('X-Direct-Only'), 'local provider header leaked'
                    assert not self.headers.get('Upgrade'), 'unexpected websocket upgrade'
                    if self.command == 'GET':
                        assert not (self.headers.get('Content-Length') or self.headers.get('Transfer-Encoding'))
                        if self.path == DISCOVERY:
                            self.doc(200, journey.discovery())
                        elif self.path == journey.mount + '/models':
                            self.doc(200, {'data': [{'id': journey.model, 'object': 'model'}]})
                        else:
                            raise AssertionError('wrong discovery or catalog mount')
                    elif op == ('POST', journey.mount + '/responses'):
                        assert self.headers.get_content_type() == 'application/json', 'not a JSON request'
                        assert 'text/event-stream' in {part.strip() for part in self.headers.get('Accept', '').split(',')}, 'SSE not accepted'
                        size = int(self.headers.get('Content-Length', '0'))
                        assert 0 < size <= 512 * 1024, 'invalid request size'
                        body = json.loads(self.rfile.read(size))
                        turn = len(journey.posts)
                        journey.check_request(body, mode, turn)
                        journey.posts.append(body)
                        events = resp(journey.answer) if turn else read_events(ARGS)
                        chunks = [f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n'.encode()
                                  for event in events]
                        self.reply(200, 'text/event-stream', chunks + [b'data: [DONE]\n\n'])
                    else:
                        raise AssertionError('wrong mount or protocol')
                except (AssertionError, KeyError, TypeError, ValueError, IndexError) as exc:
                    journey.issues.append((op, str(exc)))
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

    def check_request(self, body, mode, turn):
        assert turn in (0, 1), 'extra inference POST'
        assert body['model'] == self.model and body['stream'] is True, 'wrong model or streaming mode'
        # Go omits store in its ordinary HTTP request; Blood explicitly disables it.
        assert ('store' not in body if mode == 'go' else body['store'] is False), 'unexpected store setting'
        assert not {'messages', 'previous_response_id'} & body.keys(), 'unexpected request protocol/state'
        wire = json.dumps(body, ensure_ascii=False)
        assert not any(text in wire for text in (self.token, DIRECT_KEY, DIRECT_HEADER, self.hidden)), 'private data leaked'
        [user] = [item['content'] for item in body['input'] if item.get('role') == 'user']
        if isinstance(user, list):
            user = ''.join(item['text'] for item in user if item['type'] == 'input_text')
        assert user == PROMPT, 'changed prompt'
        tools = body['tools']
        assert all(item['type'] == 'function' for item in tools), 'unexpected provider-native tools'
        assert sorted(item['name'] for item in tools) == (
            ['manage_workspace', 'read_file'] if mode == 'go' else ['read_file']), 'unexpected local tools'
        if not turn:
            assert self.witness not in wire, 'file contents appeared before read'
            assert not any(item.get('type') in ('function_call', 'function_call_output')
                           for item in body['input']), 'unsolicited tool receipt'
            return
        call, output = body['input'][-2:]
        assert (call['type'], call['name'], call['call_id']) == ('function_call', 'read_file', CALL), 'wrong invocation identity'
        assert json.loads(call['arguments']) == ARGS, 'wrong replay arguments'
        assert (output['type'], output['call_id']) == ('function_call_output', CALL), 'wrong receipt identity'
        assert output['output'].rstrip('\n') == '1: ' + self.witness, 'file receipt did not match the actual file'


def go_read(argv, env, work, journey, effects):
    # Go asks before opening the disposable workspace file. Session-only
    # consent is the only extra CLI interaction; Blood already confines ask.
    with Chat(argv, dict(env, TERM='xterm-256color'), work) as tty:
        try:
            tty.expect('Allow workspace access?', timeout=5)
            tty.expect('Allow this session', timeout=5)
        except AssertionError:
            raise AssertionError(('Go workspace consent missing', journey.calls, journey.issues,
                                  bytes(tty.output)[-500:])) from None
        assert str(work).encode() in tty.output and len(journey.posts) == 1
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
        raise AssertionError('Go ask did not exit after session-only consent')


def drive(binary, mode, profile, *, tagged=False, wrong_model=False, gap=None):
    fx = Journey(profile, tagged=tagged, gap=gap)
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            egress_sink() as (sink, blocked), fx.peer(mode) as origin:
        cli, env, config, work = clone(Path(directory), binary, sink)
        fx.configure(config, origin)
        note = work / NOTE
        original = f'{fx.witness}\n{fx.hidden}\n'
        note.write_text(original, encoding='utf-8')
        model = MODEL if wrong_model else fx.model
        argv = [str(cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--tools', 'read_file', '-p', f'{fx.name}:{model}', PROMPT]
        with watch_effect(note, opens=True) as effects:
            if mode == 'go' and not wrong_model:
                result = go_read(argv, env, work, fx, effects)
            else:
                result = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                        text=True, capture_output=True, timeout=9)
            hits = effects()
        output = result.stdout + result.stderr
        assert not any(value in output for value in (fx.token, DIRECT_KEY, DIRECT_HEADER, fx.witness, fx.hidden))
        assert not blocked and not fx.issues, (blocked, fx.issues)
        assert list(cli.parent.iterdir()) == [cli]
        assert note.read_text(encoding='utf-8') == original
        diagnostic = (mode, profile, tagged, wrong_model, gap, result.returncode, fx.calls, output[-750:])
        discovery = [('GET', DISCOVERY)]
        if gap or (mode == 'previous' and profile != 'canonical'):
            assert result.returncode == 1 and not result.stdout and not fx.calls and not hits, diagnostic
            assert json.loads(result.stderr) == SDK_ERROR, diagnostic
            evidence = 'SDK required before HTTP or local read'
        elif wrong_model:
            assert result.returncode != 0 and not result.stdout and not hits, diagnostic
            error = 'not allowed' if mode == 'go' else 'allowed_models'
            assert error in result.stderr, diagnostic
            assert fx.calls == (discovery if mode == 'go' else []), diagnostic
            evidence = 'selected alias rejected the other profile model without inference'
        else:
            assert result.returncode == 0 and result.stdout.strip().splitlines()[-1:] == [fx.answer], diagnostic
            post = [('POST', fx.mount + '/responses')]
            expected = discovery + post * 2
            if profile == 'canonical' and mode != 'go':
                # The unchanged native canonical path rediscovers on replay.
                expected = (discovery + post) * 2
            assert fx.calls == expected, diagnostic
            assert len(fx.posts) == 2 and hits and all(event == 0x20 for event in hits), diagnostic
            evidence = f'2 scoped POST /responses; model={fx.model}; verified file read and final text'
        label = gap or profile + (' tagged' if tagged else ' untagged') + (' wrong model' if wrong_model else '')
        print(f'OK {mode} {label}: {evidence}')


def list_catalog(binary, mode, *, refresh=False):
    fx = Journey('alternate', tagged=True)
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            egress_sink() as (sink, blocked), fx.peer(mode) as origin:
        cli, env, config, work = clone(Path(directory), binary, sink)
        fx.configure(config, origin)
        args = [str(cli), 'models', '-p', fx.name, '--json']
        if refresh:
            args.append('--refresh')
        result = subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                text=True, capture_output=True, timeout=9)
        assert not blocked and not fx.issues and not fx.posts, (blocked, fx.issues, fx.posts)
        assert list(cli.parent.iterdir()) == [cli]
        output = result.stdout + result.stderr
        assert not any(value in output for value in (fx.token, DIRECT_KEY, DIRECT_HEADER))
        diagnostic = (mode, refresh, result.returncode, fx.calls, output[-750:])
        if refresh:
            assert result.returncode == 1 and not result.stdout and not fx.calls, diagnostic
            assert '--refresh is only supported for ChatGPT model listings' in result.stderr, diagnostic
            print(f'OK {mode} named --refresh: unsupported before HTTP')
        elif mode == 'previous':
            assert result.returncode == 1 and not result.stdout and not fx.calls, diagnostic
            assert 'model discovery failed' in result.stderr, diagnostic
            print('OK previous alternate tagged catalog: model discovery failed before HTTP')
        else:
            assert result.returncode == 0, diagnostic
            assert fx.calls == [('GET', DISCOVERY), ('GET', fx.mount + '/models')], diagnostic
            assert [row['id'] for row in json.loads(result.stdout)] == [fx.model], diagnostic
            print(f'OK {mode} alternate tagged catalog: selected mount listed only {fx.model}')


def launch_boundaries(binary):
    fx = Journey('named', tagged=True)
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            egress_sink() as (sink, blocked), fx.peer('current') as origin:
        cli, env, config, work = clone(Path(directory), binary, sink)
        fx.configure(config, origin)
        base = config.read_text(encoding='utf-8')
        config.write_text(base.replace(f'allowed_models: [{MODEL}]',
                                       f'allowed_models: [{MODEL}, {OTHER_MODEL}]'), encoding='utf-8')
        args = [str(cli), 'chat', '--no-session', '--skills', 'none', '--tools', 'none',
                '-p', f'{fx.alias}:{MODEL}']
        with Chat(args, dict(env, TERM='xterm-256color'), work) as tty:
            tty.expect('Type a message', idle_model=MODEL, timeout=5)
            for name, message in ((fx.alias, 'launch-only provider route'),
                                  (fx.alternate, 'provider has no supported native switch route')):
                tty.send(f'/model {name}:{OTHER_MODEL}')
                tty.expect(message, timeout=5)
                tty.send('/model')
                tty.expect(f'Current model: {fx.alias}:{MODEL}', timeout=5)
            tty.quit()
        for reserved in ('mistral', 'openai-compatible', 'openai-decisions'):
            config.write_text(base.replace(fx.alias, reserved), encoding='utf-8')
            result = subprocess.run([str(cli), 'ask', '--text', '--no-session', '--no-search',
                                     '--tools', 'none', '-p', f'{reserved}:{MODEL}', PROMPT],
                                    cwd=work, env=env, stdin=subprocess.DEVNULL,
                                    text=True, capture_output=True, timeout=6)
            assert result.returncode == 1 and not result.stdout and json.loads(result.stderr) == SDK_ERROR
        assert not fx.calls and not blocked and not fx.issues and list(cli.parent.iterdir()) == [cli]
        print('OK current launch only: no live rebind or reserved profile promotion before HTTP')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, metavar='ABS_BINARY')
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an existing absolute executable path')
    for profile, tagged in (('canonical', False), ('named', False), ('named', True), ('alternate', True)):
        drive(args.binary, args.mode, profile, tagged=tagged)
    list_catalog(args.binary, args.mode)
    if args.mode != 'previous':
        drive(args.binary, args.mode, 'alternate', tagged=True, wrong_model=True)
    if args.mode == 'current':
        # Version-specific standalone gaps belong here, not in evergreen tests.
        launch_boundaries(args.binary)
        list_catalog(args.binary, args.mode, refresh=True)
        drive(args.binary, args.mode, 'named', tagged=True, gap='use_websocket: true')
        drive(args.binary, args.mode, 'named', gap=f'models: [{{id: {MODEL}, alias: mapped}}]')


if __name__ == '__main__':
    main()
