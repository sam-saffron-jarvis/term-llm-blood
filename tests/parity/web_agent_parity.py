#!/usr/bin/env python3
"""Offline HTTP differential: web_agent_parity.py ABS_BINARY go|previous|current.

Same named profile, repository-relative read, and loopback provider fixture.
Go grants the proposed workspace for this session only; the current build allows the read
once. The previous build serves the mounted UI but rejects this same named-agent request.
The Chromium acceptance/denial journey is a separate executable test.
"""

import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
from time import monotonic
from urllib.parse import quote, urlsplit
from uuid import uuid4

from web_agent_fixture import CONTINUE_PROMPT, Fixture, PLAIN_PROMPT, PLAIN_REPLY, READ_PROMPT


def request_body(agent, prompt, previous=''):
    client = uuid4().hex
    data = {
        'stream': True, 'include_server_tools': True, 'client_message_id': client,
        'input': [{'type': 'message', 'role': 'user', 'content': prompt,
                   'client_message_id': client}],
    }
    if previous:
        data['previous_response_id'] = previous
    else:
        data.update(agent=agent, use_default_workspace=True)
    return data, client


@contextmanager
def http(server, fx, method, route, *, body=None, sid='', request_id=''):
    origin = urlsplit(server.origin)
    assert origin.scheme == 'http' and origin.hostname == '127.0.0.1', 'not a loopback fixture'
    headers = {'Authorization': f'Bearer {fx.token}', 'X-Term-LLM-UI-Version': 'fixture'}
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    if request_id:
        headers.update({'X-Term-LLM-Request-ID': request_id, 'Idempotency-Key': request_id})
    payload = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        payload = json.dumps(body).encode()
    conn = HTTPConnection(origin.hostname, origin.port, timeout=6)
    try:
        conn.request(method, '/chat' + route, body=payload, headers=headers)
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def json_ok(response):
    raw = response.read(512_000)
    assert response.status == 200, (response.status, raw[:400])
    return json.loads(raw)


def frame_stream(response):
    assert response.status == 200, (response.status, response.read(400))
    assert response.getheader('Content-Type', '').startswith('text/event-stream')
    deadline = monotonic() + 12
    event, data = '', []
    for _ in range(4_096):
        assert monotonic() < deadline, 'SSE did not settle'
        raw = response.readline(256_000)
        if not raw:
            return
        line = raw.rstrip(b'\r\n').decode()
        if line.startswith('event:'):
            event = line[6:].strip()
        elif line.startswith('data:'):
            data.append(line[5:].lstrip())
        elif not line:
            if data:
                payload = '\n'.join(data)
                if payload == '[DONE]':
                    return
                parsed = json.loads(payload)
                yield event or parsed.get('type', ''), parsed
            event, data = '', []
    raise AssertionError('SSE frame limit reached')


def completion(events):
    parts = []
    for kind, payload in events:
        if kind == 'response.output_text.delta':
            parts.append(payload['delta'])
        elif kind == 'response.completed':
            return ''.join(parts)
        elif kind in ('response.failed', 'response.cancelled', 'response.incomplete', 'error'):
            raise AssertionError((kind, payload))
        elif kind == 'response.approval.prompt':
            raise AssertionError('unexpected second approval')
    raise AssertionError('no successful terminal event')


def positive(fx, server, mode):
    data, key = request_body(fx.agent, READ_PROMPT)
    with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
        events = frame_stream(response)
        prompt = next((payload for kind, payload in events if kind == 'response.approval.prompt'), None)
        assert prompt is not None, 'real approval never appeared'
        sid = response.getheader('X-Session-Id')
        rid = response.getheader('X-Response-Id')
        assert sid and rid, 'approval stream missing identity'
        assert len(fx.requests) == 1, 'provider round advanced before approval'

    # Simulate opening the same run in a reloaded client: no original stream
    # remains, and no second user POST is used to recover the pending decision.
    session = '/v1/sessions/' + quote(sid, safe='')
    with http(server, fx, 'GET', session + '/state') as response:
        state = json_ok(response)
    assert state.get('active_run') is True and state.get('active_response_id') == rid, state
    replay = '/v1/responses/' + quote(rid, safe='') + '/events?after=0'
    with http(server, fx, 'GET', replay, sid=sid) as response:
        events = frame_stream(response)
        pending = next((payload for kind, payload in events if kind == 'response.approval.prompt'), None)
        assert pending is not None and pending['approval_id'] == prompt['approval_id'], 'pending approval was not replayed'
        assert len(fx.requests) == 1, 'reload advanced the provider round'
        if mode == 'go':
            assert pending['title'] == 'Allow workspace access?' and pending.get('is_workspace'), pending
            assert Path(pending['path']) == fx.workspace, pending
            choice = 'workspace'
        else:
            assert not pending.get('is_workspace') and not pending.get('is_write'), pending
            assert Path(pending['path']) == fx.read_path, pending
            assert {entry['choice'] for entry in pending['options']} == {'once', 'deny'}, pending
            choice = 'once'
        option, = [entry for entry in pending['options'] if entry['choice'] == choice]
        with http(server, fx, 'POST', session + '/approval', sid=sid, request_id=uuid4().hex,
                  body={'approval_id': pending['approval_id'], 'response_id': rid,
                        'choice': option['index']}) as decision:
            receipt = json_ok(decision)
            assert (receipt.get('status'), receipt.get('outcome')) == ('ok', 'accepted'), receipt
        answer = completion(events)
    assert answer == fx.read_answer, 'fresh fixture value missing from approved read answer'

    with http(server, fx, 'GET', session + '/state') as response:
        settled = json_ok(response)
    # Go uses a durable resp_msg_* cursor after commit, not the live run ID.
    cursor = settled.get('lastResponseId')
    assert cursor and (cursor.startswith('resp_msg_') if mode == 'go' else cursor == rid), settled
    data, key = request_body(fx.agent, CONTINUE_PROMPT, previous=cursor)
    with http(server, fx, 'POST', '/v1/responses', body=data, sid=sid, request_id=key) as response:
        following = completion(frame_stream(response))
        continued_sid = response.getheader('X-Session-Id')
        continued_rid = response.getheader('X-Response-Id')
        # Go omits the session's header when the caller already supplied it.
        assert continued_sid == sid or (mode == 'go' and continued_sid is None), 'continuation changed session'
        assert continued_rid not in (None, rid), 'continuation did not get its own response'
    with http(server, fx, 'GET', session + '/state') as response:
        latest = json_ok(response).get('lastResponseId')
    assert latest and latest != cursor and (mode == 'go' or latest == continued_rid), 'original session did not advance'
    assert following == fx.continue_answer, 'same-session continuation lost the fixture value'
    assert len(fx.requests) == 3, 'expected one read, one tool follow-up, and one continuation POST'
    fx.assert_clean()
    print(f'{mode}: {choice} approval; recovered pending run; verified paired native read and continuation')


def previous(fx, server):
    with http(server, fx, 'GET', '/v1/health') as response:
        json_ok(response)
    data, key = request_body(fx.agent, READ_PROMPT)
    with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
        raw = response.read(4096)
    # The previous build returns a generic invalid-input error for this named-agent request.
    assert response.status == 400 and 'Expected one user text message' in raw.decode(), (response.status, raw)
    assert not fx.requests, 'rejected named-agent request reached the provider'
    data, key = request_body('', PLAIN_PROMPT)
    with http(server, fx, 'POST', '/v1/responses', body=data, request_id=key) as response:
        assert completion(frame_stream(response)) == PLAIN_REPLY
    assert len(fx.requests) == 1, 'the plain turn on the previous build must use exactly one provider POST'
    fx.assert_clean()
    print('previous: rejected named-agent request before provider POST; plain bearer turn succeeded')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file():
        parser.error('provide an absolute executable path')
    with Fixture() as fx:
        with fx.serve(args.binary, go=args.mode == 'go', profile=args.mode != 'previous') as server:
            if args.mode == 'previous':
                previous(fx, server)
            else:
                positive(fx, server, args.mode)


if __name__ == '__main__':
    main()
