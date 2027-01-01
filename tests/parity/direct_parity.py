#!/usr/bin/env python3
"""Compare one standalone OpenCode Go direct-custom-base request.

Usage: python3 -B tests/parity/direct_parity.py ABS_BINARY go|previous|current

All three runs use fresh private state, a physically copied CLI, and the same
synthetic catalog, ask flags, and SSE answer. This is a loopback transport
comparison, not certification of a live provider or full request-body parity.
A separate case-folded live match checks literal casing and suffix handling.
The mandatory current mode also pins the SDK-only gaps of this exact wave.
These negative capability assertions do not belong in the reusable suite.
"""

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer
from test_direct_controls import MODEL, WIRE, REPLY, SDK_ERROR, configure, request
import test_direct_chat as chat_fixture


CASES = (
    ('ordinary', 'future-fixture-44', 'future-fixture-44'),
    ('case-folded-literal', 'future-fixture-44-max', 'Future-Fixture-44-Max'),
)
PROMPT = 'Check the direct chat fixture.'
ANSWER = 'direct-proof-ok'


def user_text(content):
    if isinstance(content, str):
        return content
    assert isinstance(content, list) and all(
        isinstance(part, dict) and part.get('type') == 'text' for part in content
    ), content
    return ''.join(part['text'] for part in content)


def drive(binary, mode, case, listed, selected):
    with OC(binary) as fixture:
        assert list(fixture.binary.parent.iterdir()) == [fixture.binary]
        assert not fixture.binary.samefile(binary), 'expected a physical standalone copy'
        fixture.config.write_text(
            'default_provider: opencode-go\n'
            'providers:\n'
            '  opencode-go:\n'
            '    type: opencode-go\n'
            f'    model: {selected}\n'
            f'    base_url: "{fixture.url}/v1"\n'
            f'    api_key: "{fixture.token}"\n',
            encoding='utf-8',
        )
        # Use only the direct base's availability response. The local mirror
        # override makes an accidental public metadata lookup observable;
        # the exact route assertions also reject proxy discovery and retries.
        fixture.env['OPENCODE_CATALOG_BASE_URL'] = fixture.url
        fixture.catalog = {'data': [{'id': 'deepseek-v4.1-flash'}, {'id': listed}]}
        fixture.metadata = {'opencode-go': {'models': {listed: {
            'id': listed, 'provider': {'npm': '@ai-sdk/openai'},
        }}}}
        fixture.turns = [answer(ANSWER)]
        result = fixture.run('ask', '--text', '-p', f'opencode-go:{selected}', PROMPT)
        calls = [(record['method'], record['path']) for record in fixture.requests]
        evidence = {'mode': mode, 'case': case, 'exit': result.returncode, 'calls': calls}
        diagnostic = (calls, result.returncode, result.stdout, result.stderr)

        if mode == 'previous':
            assert result.returncode == 1 and calls == [], diagnostic
            assert not fixture.posts and len(fixture.turns) == 1, diagnostic
            assert SDK_ERROR in result.stdout + result.stderr, diagnostic
            assert ANSWER not in result.stdout + result.stderr, diagnostic
            evidence['error'] = SDK_ERROR
        else:
            assert calls == [('GET', '/v1/models'), ('POST', '/v1/chat/completions')], diagnostic
            assert result.returncode == 0 and result.stdout.strip() == ANSWER, diagnostic
            assert len(fixture.posts) == 1 and not fixture.turns, diagnostic
            assert fixture.requests[0]['body'] is None, diagnostic
            for record in fixture.requests:
                headers = record['headers']
                assert headers.get('authorization') == f'Bearer {fixture.token}', 'missing fixture auth'
                assert headers.get('x-opencode-client') == 'term-llm', 'missing OpenCode attribution'
                assert headers.get('x-opencode-session'), 'missing OpenCode session header'
            body = fixture.posts[0]['body']
            assert body['model'] == selected and body['stream'] is True, body
            assert body.get('reasoning_effort') is None, body
            users = [user_text(msg['content']) for msg in body['messages'] if msg.get('role') == 'user']
            assert users == [PROMPT], users
            evidence.update(model=body['model'], stream=body['stream'], prompt=users[0], answer=ANSWER)
        print(json.dumps(evidence, sort_keys=True))


def sdk_only(f, label, model=MODEL):
    result, trace = request(f, label, model, 'none', ())
    output = result.stdout + result.stderr
    assert result.returncode == 1 and SDK_ERROR in output and REPLY not in output, (label, result)
    assert trace == [] and not f.posts, (label, trace)


def live_switches(chat, f):
    # A different unpinned selector on the same key retains its old SDK path.
    chat.send(f'/model opencode-go:{chat_fixture.ALTERNATE}')
    chat.expect(f'Model: opencode-go:{chat_fixture.ALTERNATE}')
    chat.send('This route needs the adapter.')
    chat.expect(SDK_ERROR)
    assert len(f.requests) == 4
    chat.send(f'/model other:{chat_fixture.OTHER}')
    chat.expect(f'Switched model to other:{chat_fixture.OTHER}')
    chat.send(f'/model opencode-go:{chat_fixture.MODEL}')
    chat.expect('model has no supported native OpenCode route')


def direct_gaps(binary):
    # Do not move these assertions into a test_*.py: legitimate future native
    # support must not be mistaken for a regression against the current build's scope.
    with OC(binary) as f:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
        configure(f)
        for special in ('Gemini-Future-Controls-44', 'MuSe-SpArK-Future-Controls-44', WIRE + '-high-max'):
            f.catalog = {'data': [{'id': special}]}
            sdk_only(f, f'unsupported selector {special}', model=special)
        configure(f, delegated=True)
        f.catalog = {'data': [{'id': MODEL}]}
        sdk_only(f, 'unpinned delegated route')
        f.env['DIRECT_CONTROLS_KEY'] = f.token
        configure(f, key='${DIRECT_CONTROLS_KEY}')
        sdk_only(f, 'SDK credential resolver')

    with OC(binary) as f:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url,
                     OPENCODE_API_KEY='synthetic-env-not-provider')
        configure(f)
        original = f.config.read_text(encoding='utf-8')
        f.catalog = {'data': [{'id': '  ' + MODEL.upper() + '  '}]}
        proxy = f'proxy:\n  url: {f.url}\n  token: synthetic-proxy-not-provider\n'
        for name, extra in (
            ('proxy with exemption', proxy + '  direct: [opencode-go]\n'),
            ('other active scope', proxy + '  providers: [zen]\n'),
            ('exact URL', f'    url: {f.url}/trap\n'),
            ('managed protocol header', '    headers:\n      Session-Id: do-not-send\n'),
            ('configured models', '    models: [future-custom-chat]\n'),
        ):
            f.config.write_text(original + extra, encoding='utf-8')
            sdk_only(f, name)
        configure(f, key='null')
        sdk_only(f, 'implicit YAML scalar key')
        configure(f)
        for name in ('fast', 'GLM-5.3-fast', 'deepseek-v4-pro-fast-xhigh'):
            sdk_only(f, name, model=name)

    # Also guard the six deferred selectors of the original seven-route
    # probe, independently from the mixed-case controls above.
    with OC(binary) as f:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
        for scoped, model, npm in (
            (False, 'gemini-future-44', '@ai-sdk/google'),
            (False, 'muse-spark-preview-44', '@ai-sdk/openai'),
            (True, 'future-fixture-44', '@ai-sdk/openai-compatible'),
            (True, 'catalog-responses-44', '@ai-sdk/openai'),
            (True, 'catalog-gemini-44', '@ai-sdk/google'),
            (True, 'catalog-messages-44', '@ai-sdk/anthropic'),
        ):
            configure(f, model=model, delegated=scoped,
                      key='synthetic-direct-only' if scoped else f.token)
            f.catalog = {'data': [{'id': model}]}
            f.metadata = {'opencode-go': {'npm': '@ai-sdk/openai-compatible', 'models': {
                model: {'id': model, 'provider': {'npm': npm}},
            }}}
            sdk_only(f, f'deferred model {model}', model=model)

    with OC(binary) as f:
        chat_fixture.configure(f)
        chat_fixture.guardian(f, live_switches)
    print('Current build only: 14 SDK-only controls and 6 deferred probes rejected before I/O; exact PTY rebind boundaries passed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file():
        parser.error('ABS_BINARY must be an absolute path to the executable')
    for case in CASES:
        drive(args.binary, args.mode, *case)
    if args.mode == 'current':
        direct_gaps(args.binary)


if __name__ == '__main__':
    main()
