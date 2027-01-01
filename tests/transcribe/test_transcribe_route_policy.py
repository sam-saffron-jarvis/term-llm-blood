#!/usr/bin/env python3
"""Check that unsupported transcription route settings fail before TCP connect."""

import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import wave


CANARY = 'a47-synthetic-route-marker'
TOKEN_VAR = 'A47_SYNTHETIC_DEFERRED_TOKEN'
DEFERRED_TOKEN = '${' + TOKEN_VAR + '}'
LITERAL_TOKEN = CANARY + '-literal'
HEADER = 'X-A47-Synthetic-Fixture'


def loopback_origin(listener):
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    listener.setblocking(False)
    return f'http://127.0.0.1:{listener.getsockname()[1]}'


def assert_no_connection(listeners, label):
    for destination, listener in listeners:
        # A completed TCP handshake remains accept-ready even if the client
        # exits without sending an HTTP request.
        try:
            peer, _ = listener.accept()
        except BlockingIOError:
            continue
        with peer:
            raise AssertionError((label, 'forbidden TCP connection', destination))


def settings(origin, *, provider='local', local_extra='', custom_extra='',
             token=LITERAL_TOKEN, global_extra='', unrelated_extra=''):
    return (
        f'transcription:\n  provider: {provider}\n'
        'providers:\n'
        f'  local_whisper:\n    base_url: {json.dumps(origin + "/whisper/" + CANARY)}\n'
        + local_extra
        + '  fixture_custom:\n    type: openai_compatible\n'
        + f'    base_url: {json.dumps(origin + "/v1/" + CANARY)}\n'
        + f'    api_key: {json.dumps(token)}\n'
        + custom_extra + unrelated_extra + global_extra
    )


def rejected_cases(origin, proxy):
    global_proxy = json.dumps({'url': proxy + '/' + CANARY, 'token': CANARY})
    headers = f'    headers: {json.dumps({HEADER: CANARY})}\n'
    yield 'global proxy', settings(origin, global_extra=f'proxy: {global_proxy}\n'), rb'\bproxy\b'
    yield 'unrelated provider proxy', settings(
        origin, unrelated_extra='  unused_provider:\n    PrOxY: null\n',
    ), rb'\bproxy\b'
    yield 'selected local headers', settings(origin, local_extra=headers), rb'\bheaders?\b'
    yield 'selected custom headers', settings(
        origin, provider='fixture_custom', custom_extra=headers,
    ), rb'\bheaders?\b'
    yield 'deferred custom bearer', settings(
        origin, provider='fixture_custom', token=DEFERRED_TOKEN,
    ), rb'\b(?:bearer|credentials?|api[ _-]+key)\b'


def main(binary, root):
    env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1')
    for key in ('HOME', 'PATH', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    # Only a synthetic literal is available if a regression expands this
    # reference. No credential file, tool, or real environment is supplied.
    env[TOKEN_VAR] = CANARY + '-expanded'
    config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
    config.parent.mkdir(mode=0o700)
    config.touch(mode=0o600)
    with wave.open(str(root / 'fixture.wav'), 'wb') as audio:
        audio.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\x00\x80\xff\x7f')

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as route_listener, \
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as proxy_listener:
        origin, proxy = loopback_origin(route_listener), loopback_origin(proxy_listener)
        listeners = [('selected route', route_listener), ('proxy', proxy_listener)]
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            env[key] = env[key.lower()] = proxy
        env['NO_PROXY'] = env['no_proxy'] = ''
        forbidden = (CANARY, TOKEN_VAR, HEADER, origin, proxy)
        for label, config_text, diagnostic in rejected_cases(origin, proxy):
            config.write_text(config_text, encoding='utf-8')
            expected = None
            for _ in range(2):
                try:
                    result = subprocess.run(
                        [str(binary), 'transcribe', 'fixture.wav', '--porcelain'], cwd=root,
                        env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=13,
                    )
                finally:
                    assert_no_connection(listeners, label)
                assert result.returncode > 0 and result.stdout == b'', (
                    label, 'expected rejection with empty stdout', result.returncode,
                )
                assert not any(value.encode() in result.stderr for value in forbidden), (
                    label, 'unredacted diagnostic',
                )
                assert re.search(diagnostic, result.stderr, flags=re.IGNORECASE), (
                    label, 'missing route-policy diagnostic',
                )
                if expected is None:
                    expected = result.stderr
                else:
                    assert result.stderr == expected, (label, 'unstable route-policy diagnostic')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a47-route-policy-') as temp:
        main(binary, Path(temp))
    print('OK: forbidden transcription route settings are rejected without dialing')
