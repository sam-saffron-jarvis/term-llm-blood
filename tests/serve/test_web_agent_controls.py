#!/usr/bin/env python3
"""Live HTTP fail-closed controls, plus optional native PTY control for the previous build."""

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from urllib.parse import urlsplit

from recovery_fixture import watch_effect

TIMEOUT = 6
TERMINAL = {'response.completed', 'response.failed', 'response.cancelled'}
PROMPT = 'response.approval.prompt'
IN_OPEN = 0x20
IN_CLOSE_WRITE = 0x08
IN_MOVED_TO = 0x80


@contextmanager
def request(server, method, path, *, token='', sid='', payload=None):
    base = urlsplit(server.url)
    conn = http.client.HTTPConnection(base.hostname, base.port, timeout=TIMEOUT)
    headers = {'X-Term-LLM-UI-Version': 'fixture-web-agent-controls'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
    try:
        conn.request(method, base.path.rstrip('/') + path, payload, headers)
        with conn.getresponse() as response:
            yield conn, response
    finally:
        conn.close()


def json_request(server, method, path, *, status=200, **kwargs):
    with request(server, method, path, **kwargs) as (_, response):
        data = response.read(8193)
        assert response.status == status, (method, path, status, response.status, data[:500])
        assert len(data) <= 8192, ('unbounded response', method, path)
        return json.loads(data) if data and status == 200 else data


def start(server, text, *, agent='', token=''):
    client = 'control-' + secrets.token_hex(10)
    body = {'stream': True, 'include_server_tools': True, 'no_project': True, 'agent': agent,
            'client_message_id': client, 'input': [
                {'type': 'message', 'role': 'user', 'content': text, 'client_message_id': client}]}
    return request(server, 'POST', '/v1/responses', token=token, payload=body)


def events(response):
    assert response.status == 200, (response.status, response.read(500))
    assert response.headers.get_content_type() == 'text/event-stream', response.headers
    kind = ''
    while line := response.readline(65536):
        if line.startswith(b'event: '):
            kind = line[7:].strip().decode()
        elif line.startswith(b'data: '):
            assert line.endswith(b'\n'), 'truncated event'
            data = line[6:].strip()
            if data == b'[DONE]':
                yield '[DONE]'
                continue
            item = json.loads(data)
            # Go names the type only on the event line.
            if isinstance(item, dict) and kind:
                item.setdefault('type', kind)
            yield item


def finish(stream, kind):
    items = list(stream)
    assert items and items[-1] == '[DONE]' and items.count('[DONE]') == 1, items
    terminal, = (item for item in items[:-1] if item['type'] in TERMINAL)
    assert terminal is items[-2] and terminal['type'] == kind, items
    return items[:-1]


def text_of(items):
    return ''.join(event['delta'] for event in items if event['type'] == 'response.output_text.delta')


def until_prompt(stream):
    for event in stream:
        assert isinstance(event, dict) and event['type'] not in TERMINAL, event
        if event['type'] == PROMPT:
            return event
    raise AssertionError('response ended without a real approval prompt')


def detach(conn):
    sock = conn.sock
    if sock is not None:
        sock.shutdown(socket.SHUT_RDWR)


def plain_and_no_auth(binary):
    from web_agent_fixture import Fixture, PLAIN_PROMPT, PLAIN_REPLY

    with Fixture() as fx:
        with fx.serve(binary, profile=False, auth=False, base='/ui') as server:
            with start(server, PLAIN_PROMPT) as (_, response):
                stream = finish(events(response), 'response.completed')
                sid = response.headers['X-Session-ID']
            assert sid and text_of(stream) == PLAIN_REPLY and fx.posts == 1
            assert all(item['type'] != PROMPT for item in stream), stream
            with start(server, PLAIN_PROMPT, agent='nonexistent-agent') as (_, response):
                assert response.status == 400, (response.status, response.read(500))
            json_request(server, 'POST', f'/v1/sessions/{sid}/approval', status=409,
                         payload={'approval_id': 'not-pending', 'choice': 0})
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        proc = subprocess.run(fx.argv(binary, port=port, profile=True, auth=False), cwd=fx.workspace,
                              env=fx.env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=TIMEOUT)
        assert proc.returncode != 0 and b'bearer' in (proc.stdout + proc.stderr).lower(), proc
        assert fx.posts == 1


def blocked_tools(binary):
    from web_agent_fixture import Fixture, SYSTEM, last_user, tool_call, tool_names

    prompts = ('Attempt unadvertised write.', 'Attempt traversal out of the workspace.')
    canary = secrets.token_hex(16)

    def peer(body, index):
        assert index in (0, 1) and last_user(body) == prompts[index], body
        assert tool_names(body) == {'read_file'} and SYSTEM in json.dumps(body['messages'])
        if index == 0:
            return tool_call('unsupported-write', 'write_file', {'path': 'denied.txt', 'content': canary})
        return tool_call('outside-read', 'read_file', {'path': '../outside.txt'})

    with Fixture(reply=peer) as fx, fx.serve(binary) as server:
        target = fx.deny_path
        sibling = fx.workspace.parent / 'outside.txt'
        sibling.write_text(secrets.token_hex(16) + '\n')
        original = target.read_bytes()
        with watch_effect(target, opens=True) as target_hits, watch_effect(sibling, opens=True) as outside_hits:
            for index, prompt in enumerate(prompts, 1):
                with start(server, prompt, agent=fx.agent, token=fx.token) as (_, response):
                    result = finish(events(response), 'response.failed')
                assert not any(event['type'] in {PROMPT, 'response.tool_exec.start', 'response.tool_exec.end'}
                               for event in result), result
                assert not text_of(result) and fx.posts == index, result
            assert not target_hits() and not outside_hits(), 'rejected operation touched a fixture file'
        assert target.read_bytes() == original


def pending(binary, prompt_text, *, action):
    from web_agent_fixture import Fixture

    # A YAML policy requesting yolo must not bypass explicit web prompt mode.
    config = 'chat:\n  approval_mode: yolo\n' if action == 'once' else ''
    with Fixture(config_extra=config) as fx:
        if action == 'once':
            yaml = fx.config.read_text().replace('serve:\n', 'serve:\n  approval_mode: yolo\n')
            fx.config.write_text(yaml + 'approval: {default_mode: yolo}\n')
        with fx.serve(binary) as server:
            pending_action(fx, server, prompt_text, action)


def pending_action(fx, server, prompt_text, action):
    from web_agent_fixture import DENY_REPLY, tool_names
    path = Path(fx.read_path if action == 'once' else fx.deny_path)
    if not path.is_absolute():
        path = fx.workspace / path
    expected = fx.read_value if action == 'once' else fx.deny_value
    original = path.read_bytes()
    with watch_effect(path, opens=True) as effects:
        with start(server, prompt_text, agent=fx.agent, token=fx.token) as (conn, response):
            prompt = until_prompt(events(response))
            sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
            disclosure = ' '.join(prompt.get(key, '') for key in ('path', 'body', 'work_dir'))
            assert sid and rid and path.name in disclosure and str(fx.workspace) in disclosure, prompt
            assert Path(prompt['path']) == path and prompt['is_write'] is False, prompt
            assert not prompt.get('resume_auto_available')
            choices = {item['choice']: item['index'] for item in prompt['options']}
            assert set(choices) == {'once', 'deny'}, choices
            detach(conn)

        assert len(fx.requests) == 1 and not effects(), 'action before any decision'
        assert expected not in json.dumps(fx.requests[0])
        assert tool_names(fx.requests[0]) == {'read_file'}
        cursor = prompt['sequence_number']
        run = f'/v1/responses/{rid}'
        state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
        assert state['active_response_id'] == rid, state
        saved = state.get('pending_approvals') or [state.get('pending_approval')]
        assert [entry['approval_id'] for entry in saved if entry] == [prompt['approval_id']], state

        decision = f'/v1/sessions/{sid}/approval'
        body = {'response_id': rid, 'approval_id': prompt['approval_id'],
                'choice': choices['once'], 'resume_auto': False}
        auth = dict(token=fx.token, sid=sid)
        if action == 'once':
            # Malformed, stale, unauthenticated and oversized requests cannot pick up
            # the still-queued operation. All have bounded HTTP/backend handling.
            json_request(server, 'GET', decision, status=405, **auth)
            json_request(server, 'POST', decision, status=401, sid=sid, payload=body)
            json_request(server, 'POST', decision, status=404, token=fx.token, sid='foreign', payload=body)
            json_request(server, 'POST', decision, status=400, payload=b'{', **auth)
            json_request(server, 'POST', decision, status=400, payload={**body, 'choice': 999}, **auth)
            json_request(server, 'POST', decision, status=400, payload={**body, 'resume_auto': True}, **auth)
            json_request(server, 'POST', decision, status=409, payload={**body, 'response_id': 'resp_other'}, **auth)
            json_request(server, 'POST', decision, status=413, payload=b' ' * 8192, **auth)
            assert len(fx.requests) == 1 and not effects(), 'invalid decision executed a tool'

        with request(server, 'GET', f'{run}/events?after={cursor}', **auth) as (_, response):
            assert response.headers['X-Response-ID'] == rid, response.headers
            assert response.headers['X-Term-LLM-Response-Status'] == 'in_progress', response.headers
            if action == 'cancel':
                ack = json_request(server, 'POST', run + '/cancel', payload={}, **auth)
                assert ack['id'] == rid and ack['status'] == 'cancelling', ack
                result = finish(events(response), 'response.cancelled')
            else:
                body['choice'] = choices[action]
                ack = json_request(server, 'POST', decision, payload=body, **auth)
                assert ack['status'] == 'ok', ack
                result = finish(events(response), 'response.completed')
        assert all(event['sequence_number'] > cursor and event['type'] != PROMPT for event in result), result
        assert result[-1]['response']['id'] == rid, result[-1]
        ends = [e for e in result if e['type'] == 'response.tool_exec.end']
        if action != 'cancel':
            end, = ends
            assert end['tool_name'] == 'read_file' and end['success'] is (action == 'once'), end
        else:
            assert not any(e['success'] for e in ends), ends

        # A late affirmative decision (opposite the earlier Deny, if any) must not
        # run an action. Completed decisions may return their original receipt.
        body['choice'] = choices['once']
        if action == 'cancel':
            with request(server, 'POST', decision, payload=body, **auth) as (_, late):
                assert late.status in (200, 409), (late.status, late.read(500))
                if late.status == 200:
                    receipt = json.load(late)
                    assert receipt['status'] == 'already_resolved' and receipt['outcome'] != 'accepted', receipt
        else:
            repeat = json_request(server, 'POST', decision, payload=body, **auth)
            assert repeat['status'] == 'already_resolved', repeat
            assert repeat['outcome'] == ('accepted' if action == 'once' else 'denied'), repeat

        hits = effects()
        assert hits == ([0x20] if action == 'once' else []), hits  # IN_OPEN only, no write events
    assert path.read_bytes() == original
    assert len(fx.requests) == (1 if action == 'cancel' else 2), len(fx.requests)
    if action == 'once':
        assert expected in text_of(result) and expected in json.dumps(fx.requests[1]), result
    else:
        if action == 'deny':
            assert text_of(result) == DENY_REPLY, result
        assert expected not in json.dumps(fx.requests) and expected not in json.dumps(result)
    fx.assert_clean()


def native_previous(binary):
    from continuity_fixture import ContinuityFixture, calls, enable_profile, replay, send, tool_names

    marker = secrets.token_hex(16)
    denied_value = secrets.token_hex(16)
    read = ('control-read', 'read_file', {'path': 'control.txt'})
    write = ('control-write', 'write_file', {'path': 'control.txt', 'content': denied_value})

    def peer(body, index):
        assert tool_names(body) == {'read_file', 'write_file'}
        if index in (0, 2):
            assert marker not in json.dumps(body)
            return calls(write if index == 0 else read)
        if index == 1:
            output = replay(body, write)
            assert 'denied' in output.lower() and marker not in output, output
            return 'Native denial checked.'
        output = replay(body, read)
        assert index == 3 and marker in output, output
        return 'Native report: ' + marker

    with ContinuityFixture(binary, peer, enabled=('read_file', 'write_file')) as fx:
        target = fx.cwd / 'control.txt'
        target.write_text(marker + '\n')
        with watch_effect(target, opens=True) as effects, fx.launch() as tty:
            enable_profile(tty, fx)
            send(tty, 'Attempt a native write of the marker.')
            tty.expect('Allow write_file?', timeout=TIMEOUT)
            assert not any(mask & (IN_CLOSE_WRITE | IN_MOVED_TO) for mask in effects())
            tty.send(b'n')
            tty.expect('Native denial checked.', timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)
            assert not any(mask & (IN_CLOSE_WRITE | IN_MOVED_TO) for mask in effects())
            send(tty, 'Read the marker in the allowed workspace.')
            tty.expect('Native report: ' + marker, timeout=TIMEOUT)
            tty.expect_idle(timeout=TIMEOUT)
            assert 'Allow read_file?' not in tty.screen() and effects() == [IN_OPEN]
            send(tty, '/quit')
        assert fx.posts == 4 and target.read_text() == marker + '\n'
    print('OK: previous build native write denied; workspace read proceeds after profile opt-in without a per-call prompt')


def main(argv):
    binary = Path(argv[1])
    assert binary.is_absolute() and binary.is_file(), 'provide an absolute executable path as argv[1]'
    if argv[2:] == ['--previous-build']:
        native_previous(str(binary))
        return
    assert not argv[2:], 'usage: test_web_agent_controls.py ABSOLUTE_BINARY [--previous-build]'
    from web_agent_fixture import DENY_PROMPT, READ_PROMPT

    plain_and_no_auth(str(binary))
    blocked_tools(str(binary))
    pending(str(binary), READ_PROMPT, action='once')
    pending(str(binary), DENY_PROMPT, action='deny')
    pending(str(binary), DENY_PROMPT, action='cancel')
    print('OK: plain/no-auth isolation, blocked write/traversal, invalid decision bounds, reattach/allow once, denial and response cancellation')


if __name__ == '__main__':
    main(sys.argv)
