#!/usr/bin/env python3
"""Standalone direct-protocol differential: python3 -B tests/parity/direct_protocols_parity.py ABS_BINARY go|previous|current.

The Go and current executables use the same direct-base config, CLI flags and
scripted wire events. The previous build requires the absent SDK for the same requests.
This comparison covers protocol and semantic request fields, not byte-for-byte
JSON, generated session IDs, or a live service.
"""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time
from subprocess import CompletedProcess

sys.dont_write_bytecode = True
from opencode_fixture import OC, gem, rcall, resp
from direct_parity import live_switches, sdk_only
from test_model_switch_guardian import Chat
import test_direct_chat as chat_fixture
import test_direct_controls as old_controls


SDK_ERROR = 'could not launch the provider SDK adapter'
GET = ('GET', '/v1/models')
CASES = (
    ('responses', 'muse-spark-preview-44', '/v1/responses', resp),
    ('gemini', 'gemini-future-44', '/v1/models/gemini-future-44:streamGenerateContent?alt=sse', gem),
)
CALL = 'call_protocol_read'
READ_PROMPT = 'Read parity-note.txt with read_file.'
TEXT_PROMPT = 'Check the direct Gemini fixture.'
REPLY = 'Direct proof complete.'


def standalone(f, binary):
    assert list(f.binary.parent.iterdir()) == [f.binary]
    assert not f.binary.is_symlink() and not f.binary.samefile(binary)
    # No PATH or sibling helper, inherited environment, or public mirror.
    # OC's proxies reject instead of forwarding non-loopback curl/Go requests.
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url + '/unexpected-public')


def configure(f, model, *, scoped=False, key=None, headers=''):
    key = f.token if key is None else key
    yaml = f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {model}
    base_url: "{f.url}/v1"
    api_key: "{key}"
    allowed_models: [{model}]
'''
    if headers:
        yaml += headers
    if scoped:
        yaml += f'''proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
'''
    f.config.write_text(yaml, encoding='utf-8')
    f.config.chmod(0o600)
    f.catalog = {'data': [{'id': 'deepseek-v4.1-flash'}, {'id': model}]}


def invoke(f, mode, model, prompt, read=False):
    args = ('ask', '--porcelain', '--no-session', '--skills', 'none', '--no-search',
            '--approval', 'prompt', '-p', f'opencode-go:{model}')
    if read:
        args += ('--tools', 'read_file')
    args += (prompt,)
    if not read or mode != 'go':
        return f.run(*args)

    # Go asks for human consent to its proposed workspace on first file access;
    # Blood's explicitly selected ask read tool is already cwd-confined.
    argv = [str(f.binary), *args]
    with Chat(argv, dict(f.env, TERM='xterm-256color'), f.root) as tty:
        tty.expect('Allow workspace access?', timeout=5)
        tty.expect('Allow this session', timeout=5)
        assert str(f.root).encode() in tty.output and len(f.posts) == 1
        assert os.write(tty.fd, b'2') == 1  # Once; never the remember option.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            tty.read(min(deadline, time.monotonic() + 0.05))
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.status = status
                while tty.read(time.monotonic()):
                    pass
                text = tty.output.decode('utf-8', errors='replace')
                return CompletedProcess(argv, os.waitstatus_to_exitcode(status), text, '')
        raise AssertionError('Go ask did not exit after session-only workspace approval')


def submit(f, mode, model, prompt, turns, read=False):
    f.requests.clear()
    f.posts.clear()
    f.turns[:] = turns
    result = invoke(f, mode, model, prompt, read)
    trace = [(r['method'], r['path']) for r in f.requests]
    output = result.stdout + result.stderr
    assert f.token not in output, (mode, model, 'credential in CLI output')
    return result, trace


def requires_sdk(result, trace):
    assert result.returncode == 1 and not trace, (result, trace)
    assert SDK_ERROR in result.stdout + result.stderr, result
    assert REPLY not in result.stdout + result.stderr, result


def response_request(body, mode, model, prompt):
    assert body['model'] == model and body['stream'] is True and body['store'] is False, body
    assert body['include'] == ['reasoning.encrypted_content'], body
    assert not {'messages', 'contents', 'previous_response_id'} & body.keys(), body.keys()
    user, = [item for item in body['input'] if item.get('role') == 'user']
    content = user['content']
    if isinstance(content, list):
        content = ''.join(part['text'] for part in content if part['type'] == 'input_text')
    assert content == prompt, content
    assert all(tool['type'] == 'function' for tool in body['tools'])
    tools = sorted(tool['name'] for tool in body['tools'])
    # Go additionally exposes its workspace-management tool in this mode.
    assert tools == (['manage_workspace', 'read_file'] if mode == 'go' else ['read_file']), tools


def read_events(arguments):
    # Go emits callable tools from item events, not the completed output
    # list alone. Keep the terminal event from the shared fixture encoder.
    complete, = rcall('read_file', arguments, ident=CALL)
    item, = complete['response']['output']
    return [
        {'type': 'response.output_item.added', 'output_index': 0,
         'item': dict(item, status='in_progress', arguments='')},
        {'type': 'response.function_call_arguments.delta', 'output_index': 0,
         'item_id': item['id'], 'delta': item['arguments']},
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        complete,
    ]


def drive(binary, mode, protocol, model, endpoint, encode):
    read = protocol == 'responses'
    prompt = READ_PROMPT if read else TEXT_PROMPT
    with OC(binary) as f:
        standalone(f, binary)
        configure(f, model)
        nonce = 'synthetic-read-' + secrets.token_hex(8)
        arguments = {'path': 'parity-note.txt', 'start_line': 1, 'end_line': 1}
        if read:
            (f.root / arguments['path']).write_text(nonce + '\n', encoding='utf-8')
        turns = [read_events(arguments), encode(REPLY)] if read else [encode(REPLY)]
        result, trace = submit(f, mode, model, prompt, turns, read)
        if mode == 'previous':
            requires_sdk(result, trace)
            assert not f.posts and f.turns == turns
            print(f'{mode} {model}: SDK required before I/O')
            return

        expected = [GET] + [('POST', endpoint)] * len(turns)
        assert trace == expected, (mode, model, trace, result)
        text = result.stdout.strip().splitlines() if read and mode == 'go' else [result.stdout.strip()]
        assert result.returncode == 0 and text[-1:] == [REPLY], (mode, model, result)
        assert not f.turns, (mode, model, 'missing fixture exchange')
        assert f.requests[0]['body'] is None
        for req in f.requests:
            headers = req['headers']
            assert headers.get('authorization') == f'Bearer {f.token}', (mode, model, 'missing Bearer')
            assert headers.get('x-opencode-client') == 'term-llm', (mode, model, 'missing attribution')
            assert headers.get('x-opencode-session'), (mode, model, 'missing session header')
            if req['method'] == 'POST':
                assert headers.get('accept') == 'text/event-stream'
                assert headers.get('content-type') == 'application/json'
            if protocol == 'responses' and req['method'] == 'POST':
                assert headers.get('session_id') == headers['x-opencode-session']
            else:
                assert 'session_id' not in headers
            if protocol == 'gemini' and req['method'] == 'POST':
                assert headers.get('x-goog-api-key') == f.token, (mode, model, 'missing Gemini key')
            else:
                assert 'x-goog-api-key' not in headers, (mode, model, 'unexpected Gemini key')
            assert f.token not in json.dumps(req['body']), (mode, model, 'credential in request body')
        if read:
            initial, follow_up = [req['body'] for req in f.posts]
            for body in (initial, follow_up):
                response_request(body, mode, model, prompt)
            assert nonce not in json.dumps(initial), initial
            call, = [part for part in follow_up['input'] if part.get('type') == 'function_call']
            receipt, = [part for part in follow_up['input'] if part.get('type') == 'function_call_output']
            assert call['call_id'] == receipt['call_id'] == CALL
            assert call['name'] == 'read_file' and json.loads(call['arguments']) == arguments, call
            assert receipt['output'].strip() == f'1: {nonce}', receipt
            assert len({post['headers']['x-opencode-session'] for post in f.posts}) == 1
        else:
            post, = f.posts
            body = post['body']
            assert not {'model', 'stream', 'messages', 'input', 'tools'} & body.keys(), body.keys()
            user, = [item for item in body['contents'] if item.get('role') == 'user']
            assert user['parts'] == [{'text': prompt}], user
        routes = ' -> '.join(f'{method} {path}' for method, path in trace)
        print(f'{mode} {model}: {routes}; {"verified read receipt; " if read else ""}answer verified')


def protocol_switches(chat, f):
    # Selecting an allowed ID at launch and switching to it from a different
    # binding are separate permissions. A same-key selection still needs the
    # SDK before I/O; a cross-key switch cannot acquire an unpinned route.
    for _, model, _, _ in CASES:
        chat.send(f'/model opencode-go:{model}')
        chat.expect(f'Model: opencode-go:{model}')
        chat.send('This route needs the adapter.')
        chat.expect(SDK_ERROR)
        assert len(f.requests) == 4
    live_switches(chat, f)  # Switches to the other provider after the old probes.
    for _, model, _, _ in CASES:
        chat.send(f'/model opencode-go:{model}')
        chat.expect('model has no supported native OpenCode route')
        assert len(f.requests) == 4


def protocol_gaps(binary):
    # These are the current build's scope boundaries, not permanent capability assertions.
    with OC(binary) as f:
        standalone(f, binary)
        f.env['DIRECT_FIXTURE_KEY'] = f.token
        for model, config in (
            ('future-fixture-44', {'scoped': True}),
            ('catalog-responses-44', {'scoped': True}),
            ('catalog-gemini-44', {'scoped': True}),
            ('catalog-messages-44', {'scoped': True}),
            ('muse-spark-preview-44', {'key': '${DIRECT_FIXTURE_KEY}'}),
            ('gemini-future-44', {'headers': '    headers:\n      X-Goog-Api-Client: synthetic-configured\n'}),
            ('gemini-future-44', {'scoped': True, 'key': 'synthetic-direct-only'}),
            ('muse-spark-preview-44', {'scoped': True, 'key': 'synthetic-direct-only'}),
        ):
            configure(f, model, **config)
            result, trace = submit(f, 'current', model, TEXT_PROMPT, [])
            requires_sdk(result, trace)

        # Credentials in managed headers are a hard policy refusal, not
        # an SDK-only setting. Match the native previous Chat preflight failure.
        for _, model, _, _ in CASES:
            configure(f, model, headers='    headers:\n      X-Goog-Api-Key: synthetic-configured\n')
            result, trace = submit(f, 'current', model, TEXT_PROMPT, [])
            assert result.returncode == 1 and trace == [], (model, result, trace)
            assert SDK_ERROR not in result.stdout + result.stderr
            assert json.loads(result.stderr) == {
                'event': 'error',
                'message': 'cannot open direct OpenCode Go catalog; check provider configuration and model policy',
            }, result
    with OC(binary) as f:
        standalone(f, binary)
        old_controls.configure(f)
        original = f.config.read_text(encoding='utf-8')
        proxy = f'proxy:\n  url: {f.url}\n  token: synthetic-proxy-not-provider\n'
        for label, extra in (
            ('proxy with exemption', proxy + '  direct: [opencode-go]\n'),
            ('other active scope', proxy + '  providers: [zen]\n'),
            ('exact URL', f'    url: {f.url}/trap\n'),
            ('managed protocol header', '    headers:\n      Session-Id: do-not-send\n'),
            ('configured models', '    models: [future-custom-chat]\n'),
        ):
            f.config.write_text(original + extra, encoding='utf-8')
            sdk_only(f, label)
        old_controls.configure(f, key='null')
        sdk_only(f, 'implicit YAML scalar key')
        old_controls.configure(f)
        for selector in ('future-controls-44-high-max', 'fast', 'GLM-5.3-fast', 'deepseek-v4-pro-fast-xhigh'):
            sdk_only(f, 'unsupported selector', model=selector)

    with OC(binary) as f:
        standalone(f, binary)
        chat_fixture.configure(f)
        config = f.config.read_text(encoding='utf-8')
        allowed = ', '.join(model for _, model, _, _ in CASES)
        f.config.write_text(config.replace(f'{chat_fixture.ALTERNATE}]',
                                           f'{chat_fixture.ALTERNATE}, {allowed}]'), encoding='utf-8')
        chat_fixture.guardian(f, protocol_switches)
    print('Current scope: delegated/unsupported config and inherited Guardian/rebind checks passed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file():
        parser.error('ABS_BINARY must be an absolute path to the executable')
    for case in CASES:
        drive(args.binary, args.mode, *case)
    if args.mode == 'current':
        protocol_gaps(args.binary)


if __name__ == '__main__':
    main()
