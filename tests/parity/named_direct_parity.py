#!/usr/bin/env python3
"""Offline named direct-provider differential: named_direct_parity.py ABS_BINARY go|previous|current.

Exercises a real copied CLI with the same Go YAML, live models response and
streamed text in every mode. This checks specific loopback paths, not any live
service or pricing parity. Historical failures are assertions only in previous mode;
temporary native gaps are assertions only in candidate mode.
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
from uuid import uuid4

sys.dont_write_bytecode = True
from test_grok_journey import FixtureHandler, egress_sink


CASES = (('zen', 'deepseek-v4-flash'), ('opencode-go', 'future-fixture-44'))
PROMPT = 'Check the selected direct provider profile.'
PARTS = ('Named direct ', 'profile loopback verified.')
ANSWER = ''.join(PARTS)
TOKEN = 'synthetic-direct-parity'
SDK_ERROR = 'could not launch the provider SDK adapter'


def stream(model):
    deltas = [{'role': 'assistant', 'content': PARTS[0]}, {'content': PARTS[1]}, {}]
    for delta, finish in zip(deltas, (None, None, 'stop')):
        chunk = {'id': 'chatcmpl', 'object': 'chat.completion.chunk', 'model': model,
                 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        yield f'data: {json.dumps(chunk)}\n\n'.encode()
    yield b'data: [DONE]\n\n'


def user_text(content):
    if isinstance(content, str):
        return content
    assert isinstance(content, list) and all(part['type'] == 'text' for part in content)
    return ''.join(part['text'] for part in content)


@contextmanager
def origin(mount, model, models, requests, mismatches, effort=None):
    class Handler(FixtureHandler):
        def route(self):
            call = self.command, self.path
            requests.append(call)
            try:
                assert self.headers.get_all('Authorization') == [f'Bearer {TOKEN}'], 'selected authentication'
                if call == ('GET', mount + '/models'):
                    self.doc(200, {'data': [{'id': mid} for mid in models]})
                elif call == ('POST', mount + '/chat/completions'):
                    length = int(self.headers['Content-Length'])
                    assert 0 < length <= 65536, 'POST length'
                    body = json.loads(self.rfile.read(length))
                    assert body['model'] == model and body['stream'] is True, 'selected streamed model'
                    assert body.get('reasoning_effort') == effort, 'reasoning effort'
                    users = [user_text(msg['content']) for msg in body['messages'] if msg['role'] == 'user']
                    assert users == [PROMPT], 'user prompt'
                    assert not body.get('tools'), 'no requested tools'
                    self.reply(200, 'text/event-stream', list(stream(model)))
                else:
                    raise AssertionError('unrecognized route')
            except (AssertionError, KeyError, TypeError, ValueError) as exc:
                mismatches.append((call, str(exc)))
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


def clone(root, binary, sink):
    bindir = root / 'bin'
    bindir.mkdir(mode=0o700)
    cli = bindir / 'term-llm'
    shutil.copy2(binary, cli)
    assert list(bindir.iterdir()) == [cli] and not cli.is_symlink() and not cli.samefile(binary)
    env = dict(PATH=str(bindir), TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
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
    work = root / 'work'
    work.mkdir(mode=0o700)
    return cli, env, config, work


def drive(binary, mode, family, model, profile, label, *, selector=None, effort=None):
    mount = '/custom/' + family
    models = ('big-pickle', 'demo-free', model)
    expected_ids = {model} if family == 'zen' else set(models)
    requests, mismatches = [], []
    with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
            origin(mount, model, models, requests, mismatches, effort) as url, \
            egress_sink() as (sink, blocked):
        cli, env, config, work = clone(Path(directory), binary, sink)
        config.write_text(f'''default_provider: {profile}
provider_discovery: config
providers:
  {profile}:
    type: {family}
    api_key: {TOKEN}
    base_url: {url}{mount}
    model: {model}
''', encoding='utf-8')
        config.chmod(0o600)
        commands = (
            ('ask', '--text', '--no-search', '--no-session',
             '-p', f'{profile}:{selector or model}', PROMPT),
            ('models', '-p', profile, '--json'),
        )
        for args in (commands[:1] if selector else commands):
            requests.clear()
            result = subprocess.run([str(cli), *args], env=env, cwd=work, capture_output=True,
                                    text=True, encoding='utf-8', timeout=10)
            assert list(cli.parent.iterdir()) == [cli], 'standalone directory contents changed'
            assert not blocked, 'unexpected public metadata or external fallback'
            assert not mismatches, mismatches
            out = result.stdout + result.stderr
            assert TOKEN not in out, 'fixture credential leaked to output'
            diagnostic = (mode, family, label, args[0], result.returncode, requests, out[:500])
            if mode == 'previous':
                error = SDK_ERROR if args[0] == 'ask' else 'model discovery failed'
                assert result.returncode == 1 and not requests and error in out, diagnostic
                assert ANSWER not in out, diagnostic
                evidence = 'SDK adapter required before HTTP' if args[0] == 'ask' else 'discovery failed before HTTP'
            elif args[0] == 'ask':
                expected = [('POST', mount + '/chat/completions')]
                if family == 'opencode-go':
                    expected.insert(0, ('GET', mount + '/models'))
                assert result.returncode == 0 and result.stdout.strip() == ANSWER, diagnostic
                assert requests == expected, diagnostic
                evidence = f'{"GET models + " if family == "opencode-go" else ""}POST chat/completions; model={model}; streamed answer'
            else:
                assert result.returncode == 0 and requests == [('GET', mount + '/models')], diagnostic
                rows = json.loads(result.stdout)
                ids = [row['id'] for row in rows]
                assert sorted(ids) == sorted(expected_ids), diagnostic
                evidence = 'GET models; IDs=' + ','.join(sorted(ids))
            print(f'OK {mode} {family} {label} {args[0]}: {evidence}')


def sdk_boundaries(binary):
    # Temporary standalone limitations belong here, not in evergreen tests.
    for family, model in CASES:
        with tempfile.TemporaryDirectory(prefix='tl-') as directory, \
                egress_sink() as (sink, traffic):
            cli, env, config, work = clone(Path(directory), binary, sink)
            env['OPTIONAL_HEADER'] = 'synthetic-optional-header'
            def configure(profile, extra=''):
                config.write_text(f"""default_provider: {profile}
provider_discovery: config
providers:
  {profile}:
    type: {family}
    model: {model}
    base_url: {sink}/inactive
    api_key: {TOKEN}
{extra}
""", encoding='utf-8')
                config.chmod(0o600)

            for label, profile, extra in (
                ('delegated', 'researchlab', f'proxy:\n  url: {sink}\n  token: synthetic-opaque-proxy-token\n  providers: [researchlab]'),
                ('delegate all', 'researchlab', f'proxy:\n  url: {sink}\n  token: synthetic-opaque-proxy-token'),
                ('mapped model', 'researchlab', f'    models: [{{id: {model}, alias: local}}]'),
                ('header reference', 'researchlab', '    headers: {X-Optional: "$OPTIONAL_HEADER"}'),
                ('built-in shadow', 'openrouter', ''),
            ):
                configure(profile, extra)
                for args, expected in (
                    (['ask', '--no-search', '--text', '--no-session', '-p', f'{profile}:{model}', PROMPT], SDK_ERROR),
                    (['models', '-p', profile, '--json'], 'model discovery failed'),
                ):
                    result = subprocess.run([cli, *args], cwd=work, env=env, timeout=6,
                                            capture_output=True, text=True, stdin=subprocess.DEVNULL)
                    assert not traffic, (label, args[0], traffic)
                    assert result.returncode == 1 and expected in result.stderr, (label, args[0], result)
                    assert TOKEN not in result.stdout + result.stderr
                print(f'OK current {family} {label}: ask + models pre-HTTP SDK boundary')
            configure('researchlab')
            result = subprocess.run([cli, 'models', '--refresh', '-p', 'researchlab'], cwd=work,
                                    env=env, timeout=6, capture_output=True, text=True)
            assert result.returncode == 1 and '--refresh' in result.stderr and not traffic, result
            print(f'OK current {family}: unsupported refresh before HTTP')


def launch_only(binary):
    from contextlib import closing
    from chat_session_fixture import Terminal
    from opencode_fixture import answer
    from test_named_direct_shared import Direct, OTHER_MODEL, SIBLING

    for family, model in CASES:
        with Direct(binary, 'researchlab', family, model) as fx:
            args = [str(fx.binary), 'chat', '-p', fx.pin, '--no-session', '--tools', 'none']
            with closing(Terminal(str(fx.binary), args, fx.env, fx.workspace, 34, 160)) as tty:
                tty.expect_idle(timeout=5)
                for selector, error in ((f'{fx.name}:{OTHER_MODEL}', 'launch-only provider route'),
                                        (f'{SIBLING}:{model}', 'no supported native switch route')):
                    tty.send(f'/model {selector}\r'.encode())
                    tty.expect(error, timeout=4)
                    tty.expect_idle(timeout=4)
                    fx.assert_idle()
                fx.pending.append(answer(ANSWER))
                tty.send((PROMPT + '\r').encode())
                tty.expect(ANSWER, timeout=5)
                tty.expect_idle(timeout=4)
                fx.take()
                tty.send(b'/quit\r')
                tty.finish(timeout=4)
        print(f'OK current {family}: same-key and cross-key refusals retain launch binding')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    for family, model in CASES:
        drive(args.binary, args.mode, family, model, 'researchlab', 'researchlab')
        drive(args.binary, args.mode, family, model, 'lab-' + uuid4().hex[:12], 'generated name')
    for family, selector, wire, effort in (
        ('zen', 'big_pickle', 'big-pickle', None),
        ('zen', 'deepseek-v4-flash-high', 'deepseek-v4-flash', 'high'),
        ('opencode-go', 'deepseek-v4-pro-high', 'deepseek-v4-pro-high', None),
        ('opencode-go', 'deepseek-v4-pro-high', 'deepseek-v4-pro', 'high'),
    ):
        drive(args.binary, args.mode, family, wire, 'model-lab', selector,
              selector=selector, effort=effort)
    if args.mode == 'current':
        sdk_boundaries(args.binary)
        launch_only(args.binary)


if __name__ == '__main__':
    main()
