#!/usr/bin/env python3
"""B8d: direct configuration ownership, catalog bounds and cancellation."""

from pathlib import Path
import signal
import subprocess
import sys
import threading

from opencode_fixture import OC, answer
from test_direct_controls import ask, configure, GET, MODEL, POST, REPLY, WIRE


def ownership(f):
    configure(f)
    original = f.config.read_text(encoding='utf-8')
    f.catalog = {'data': [{'id': '  ' + MODEL.upper() + '  '}]}
    f.env['OPENCODE_API_KEY'] = f.token
    f.config.write_text(original.replace(f'    api_key: "{f.token}"',
                                         '    headers:\n      X-Fixture: ordinary-header'), encoding='utf-8')
    (body,) = ask(f, 'environment key, custom headers', (GET, POST), scripts=[answer(REPLY)])
    assert body['model'] == MODEL and not body.get('reasoning_effort')
    assert all(r['headers'].get('x-fixture') == 'ordinary-header' for r in f.requests)

    proxy = f'proxy:\n  url: {f.url}\n  token: synthetic-proxy-not-provider\n'
    f.env['OPENCODE_API_KEY'] = 'synthetic-env-not-provider'
    f.config.write_text(original + proxy + '  providers: []\n', encoding='utf-8')
    ask(f, 'inactive proxy and configured key precedence', (GET, POST), scripts=[answer(REPLY)])
    # A malformed scope must never be interpreted as a direct exemption.
    f.config.write_text(original + proxy + '  providers: [opencode-go]\n  direct: [opencode-go]\n',
                        encoding='utf-8')
    ask(f, 'contradictory proxy selections', (), error='policy')
    configure(f)
    f.catalog = {'data': []}
    (body,) = ask(f, 'ordinary valid miss', (GET, POST), model=WIRE, scripts=[answer(REPLY)])
    assert body['model'] == WIRE and not body.get('reasoning_effort')


def limits(f):
    configure(f)
    f.catalog = {'data': [{'id': MODEL}, {'id': 7}]}
    ask(f, 'invalid ID after hit', (GET,), error='catalog')
    f.catalog = {'data': [{'id': MODEL}] * 4097}
    ask(f, 'row cap', (GET,), error='too many')
    f.catalog = {'data': [{'id': MODEL}], 'padding': 'p' * (4 * 1024 * 1024)}
    ask(f, 'byte cap', (GET,), error='discovery')


def cancel(f):
    configure(f)
    arrived, release = threading.Event(), threading.Event()

    class Delayed(dict):
        def items(self):
            arrived.set()
            release.wait(8)
            return super().items()

    f.catalog = Delayed(data=[{'id': MODEL}])
    proc = subprocess.Popen([f.binary, 'ask', '--text', '--no-session', '--tools', 'none',
                             '-p', 'opencode-go:' + MODEL, 'Please wait.'],
                            cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert arrived.wait(3), 'GET never arrived'
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=3)
        assert proc.returncode != 0 and not out and f.token.encode() not in err
        assert [(r['method'], r['path']) for r in f.requests] == [GET]
    finally:
        release.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
    f.catalog = {'data': [{'id': MODEL}]}
    ask(f, 'fresh control after cancellation', (GET, POST), scripts=[answer(REPLY)])


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for case in (ownership, limits, cancel):
        with OC(sys.argv[1]) as fixture:
            assert list(fixture.binary.parent.iterdir()) == [fixture.binary]
            fixture.env.update(PATH=str(fixture.binary.parent), OPENCODE_CATALOG_BASE_URL=fixture.url)
            case(fixture)
    print('PASS: B8d binding, credentials, catalog bounds and interrupt before POST')
