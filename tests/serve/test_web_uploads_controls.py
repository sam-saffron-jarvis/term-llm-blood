#!/usr/bin/env python3
"""Exercise attachment mistakes against a real disposable web executable.

No Playwright or provider mocks in the product: this script uses the pinned
composer's wire shape, the installed fixture profile, and a streaming loopback
Chat Completions peer. The separate Chromium test covers the composer itself.
"""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import socket
import sys
from urllib.parse import quote

from recovery_fixture import watch_effect
from web_agent_fixture import PLAIN_PROMPT, PLAIN_REPLY
from web_uploads_fixture import ATTACH_PROMPT, Fixture
from test_web_agent_controls import events, finish, json_request, text_of, until_prompt


MAX_BYTES = 64 * 1024
MAX_COUNT = 4
MAX_STAGED = 32
MISSING_ID = 'upl_' + 'A' * 43  # Valid reference shape, never staged.
CHARGE_PROMPT = 'A rejected draft must not become a provider turn.'
INLINE_FILE = {'type': 'input_file', 'filename': 'draft.txt',
               'file_data': 'data:text/plain;base64,ZHJhZnQ='}


@contextmanager
def request(server, method, path, *, body=None, headers=None, bearer=True):
    fields = {'X-Term-LLM-UI-Version': 'fixture-uploads-controls', 'Accept': 'application/json'}
    if bearer:
        fields['Authorization'] = 'Bearer ' + server.token
    fields.update(headers or {})
    conn = server.connect(timeout=4)
    try:
        conn.request(method, server.base.rstrip('/') + path, body, fields)
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def json_body(response):
    body = response.read(8193)
    assert len(body) <= 8192, 'unbounded service response'
    assert response.headers.get_content_type() == 'application/json', (
        response.status, body[:300])
    return json.loads(body)


def rejected(response, expected, message, *, code=None):
    data = json_body(response)
    assert response.status in expected, (response.status, expected, data)
    error = data['error']
    assert re.search(message, error['message'], re.I), (message, error)
    if code is not None:
        assert error['code'] == code, error


def upload(server, name, media_type, data, *, bearer=True):
    return request(server, 'POST', '/uploads', bearer=bearer, body=data, headers={
        'Content-Type': media_type, 'X-Term-LLM-Upload-Filename': quote(name, safe=''),
    })


def stage(server, name, media_type, data):
    with upload(server, name, media_type, data) as response:
        receipt = json_body(response)
        assert response.status == 201, (response.status, receipt)
    assert receipt['filename'] == name and receipt['media_type'] == media_type, receipt
    assert type(receipt['size_bytes']) is int and receipt['size_bytes'] == len(data), receipt
    ref = receipt['upload_id']
    assert re.fullmatch(r'upl_[A-Za-z0-9_-]{43}', ref), receipt
    return ref


def send(server, prompt, *, refs=(), agent='', bearer=True, inline=()):
    message_id = 'control-' + secrets.token_hex(10)
    parts = [{'type': 'input_upload', 'upload_id': ref} for ref in refs]
    parts.extend(inline)
    content = [*parts, {'type': 'input_text', 'text': prompt}] if parts else prompt
    body = {'stream': True, 'include_server_tools': True, 'no_project': True,
            'client_message_id': message_id, 'input': [
                {'type': 'message', 'role': 'user', 'content': content,
                 'client_message_id': message_id}]}
    if agent:
        body['agent'] = agent
    return request(server, 'POST', '/v1/responses', bearer=bearer,
                   body=json.dumps(body).encode(), headers={
                       'Content-Type': 'application/json', 'Idempotency-Key': message_id,
                       'X-Term-LLM-Request-ID': message_id,
                   })


def capabilities(server, *, bearer=True):
    with request(server, 'GET', '/v1/capabilities', bearer=bearer) as response:
        assert response.status == 200, response.status
        return json_body(response)['attachments']


def stop_mid_upload(server):
    # Model closing the tab during an ordinary known-length file upload. No
    # upload receipt is available, and the server must not consume a slot.
    head = (f'POST {server.base}/uploads HTTP/1.1\r\n'
            f'Host: 127.0.0.1:{server.port}\r\n'
            f'Authorization: Bearer {server.token}\r\n'
            'Accept: application/json\r\nContent-Type: text/plain\r\n'
            'X-Term-LLM-Upload-Filename: interrupted.txt\r\n'
            'Content-Length: 256\r\nConnection: close\r\n\r\n').encode('ascii')
    with socket.create_connection(('127.0.0.1', server.port), timeout=1) as conn:
        conn.sendall(head + b'Only the start of the file was sent.')
        conn.shutdown(socket.SHUT_WR)
        try:
            with conn.makefile('rb') as stream:
                head = stream.readline(128)
        except (ConnectionResetError, TimeoutError):
            return  # Dropping a half-delivered request is permitted.
        if head:
            assert re.match(rb'HTTP/1\.[01] [45]\d\d ', head), head


def supported_controls(binary):
    with Fixture(approval=False) as fx, fx.serve(binary) as server:
        caps = capabilities(server)
        assert caps['upload_refs']['version'] == 1, caps
        assert (caps['max_bytes'], caps['max_count']) == (MAX_BYTES, MAX_COUNT), caps
        assert {'text/plain', 'image/png'} <= set(caps['mime_types']), caps
        assert {'.txt', '.png'} <= set(caps['extensions']), caps

        with request(server, 'GET', '/v1/capabilities', bearer=False) as r:
            rejected(r, {401}, r'unauthor|token|authenticat|refused')
        with upload(server, 'unauthenticated.txt', 'text/plain', b'Not authorized.', bearer=False) as r:
            rejected(r, {401}, r'unauthor|token|authenticat|refused')
        # Ordinary file picker errors: unsupported document, invalid file
        # contents despite the expected suffix, and a file just over the cap.
        cases = (
            ('empty.txt', 'text/plain', b'', {400}, 'invalid_upload', r'nonempty|empty'),
            ('label/misplaced.txt', 'text/plain', b'Label only.', {400}, 'invalid_upload', r'filename'),
            ('wrong.png', 'text/plain', b'Not a PNG.', {415}, 'unsupported_upload_type', r'type'),
            ('not-text.txt', 'text/plain', b'one\x00two', {400}, 'invalid_upload', r'attachment'),
            ('draft.json', 'application/json', b'{"draft":true}', {415},
             'unsupported_upload_type', r'unsupported|type'),
            ('legacy-encoding.txt', 'text/plain', b'Old encoding \xe9\n', {400, 415},
             None, r'upload|text|file|utf'),
            ('broken.png', 'image/png', fx.image_path.read_bytes()[:24], {400, 415},
             None, r'upload|image|file|png'),
            ('one-byte-too-many.txt', 'text/plain', b'x' * (MAX_BYTES + 1), {413},
             'upload_too_large', r'large|size|limit|bytes'),
        )
        for name, media_type, data, statuses, code, message in cases:
            with upload(server, name, media_type, data) as r:
                rejected(r, statuses, message, code=code)
            assert fx.posts == 0, f'overbilling: rejected upload {name} reached the provider'

        stop_mid_upload(server)
        assert fx.posts == 0
        text = stage(server, fx.text_path.name, 'text/plain', fx.text_path.read_bytes())
        image = stage(server, fx.image_path.name, 'image/png', fx.image_path.read_bytes())
        removed = b'Removed draft marker ' + secrets.token_hex(16).encode()
        extra = [stage(server, 'remove-before-send.txt', 'text/plain', removed),
                 stage(server, 'extra-1.txt', 'text/plain', b'Extra one.'),
                 stage(server, 'extra-2.txt', 'text/plain', b'Extra two.')]
        assert len(set([text, image, *extra])) == 5 and fx.posts == 0

        # A stale draft contains a valid ref followed by an absent one. The
        # rejection must be atomic: the positive send still uses the valid ref.
        with send(server, CHARGE_PROMPT, inline=(INLINE_FILE,), agent=fx.agent) as r:
            rejected(r, {400, 415}, r'upload|attachment|unsupported|user text message')
        with send(server, CHARGE_PROMPT, inline=({'type': 'input_upload'},), agent=fx.agent) as r:
            rejected(r, {400}, r'upload')
        with send(server, CHARGE_PROMPT, refs=(text, text), agent=fx.agent) as r:
            rejected(r, {400, 410}, r'duplicate|upload|attachment')
        with send(server, CHARGE_PROMPT, refs=(text, MISSING_ID), agent=fx.agent) as r:
            rejected(r, {410}, r'upload|attachment')
        with send(server, CHARGE_PROMPT, refs=(text, image, *extra), agent=fx.agent) as r:
            rejected(r, {400, 413}, r'count|maximum|too many|limit|at most|only|four')
        assert fx.posts == 0, 'overbilling: a rejected send reached the provider'

        # Composer removal omits the draft ref; POST /uploads does not grant
        # implicit permission to send it. The peer validates actual TXT/PNG
        # bytes and profile instructions from this one accepted provider turn.
        with send(server, ATTACH_PROMPT, refs=(text, image), agent=fx.agent) as r:
            stream = finish(events(r), 'response.completed')
            assert r.headers['X-Session-ID']
        assert text_of(stream) == fx.attach_answer and fx.posts == 1, stream
        wire = json.dumps(fx.requests[0]['messages'])
        assert removed.decode() not in wire and 'remove-before-send.txt' not in wire
        assert CHARGE_PROMPT not in wire

        # Copying a submitted ref into a new session should not re-send it.
        with send(server, CHARGE_PROMPT, refs=(image,), agent=fx.agent) as r:
            rejected(r, {409, 410}, r'upload|attachment')
        assert fx.posts == 1, 'overbilling: an out-of-session ref reached the provider'

        # Exercise the process ceiling with tiny drafts. Staged uploads do not
        # call the provider, and invalid or interrupted attempts use no slots.
        for i in range(MAX_STAGED - 5):
            data = b'x' * MAX_BYTES if i == 0 else f'Local draft {i}.'.encode()
            stage(server, f'draft-{i}.txt', 'text/plain', data)
        with upload(server, 'one-too-many.txt', 'text/plain', b'Staging pool is full.') as r:
            rejected(r, {503}, r'busy|capacity|full|limit|slots|space', code='uploads_busy')
        assert fx.posts == 1


def approval_controls(binary):
    # Here the attachment-bearing user turn itself triggers the read. Exercise
    # both the consented provider follow-up and cancellation without a grant.
    for cancel in (True, False):
        with Fixture(approval=True) as fx, fx.serve(binary) as server, \
                watch_effect(fx.read_path, opens=True) as effects:
            refs = [stage(server, path.name, mime, path.read_bytes()) for path, mime in (
                (fx.text_path, fx.text_type), (fx.image_path, fx.image_type),
            )]
            with send(server, ATTACH_PROMPT, refs=refs, agent=fx.agent) as response:
                stream = events(response)
                decision = until_prompt(stream)
                sid = response.headers['X-Session-ID']
                rid = response.headers['X-Response-ID']
                assert decision['path'] == str(fx.read_path) and fx.posts == 1 and not effects()
                fx.assert_attachments(fx.requests[0])
                auth = dict(token=fx.token, sid=sid)
                if cancel:
                    ack = json_request(server, 'POST', f'/v1/responses/{rid}/cancel', payload={}, **auth)
                    assert ack['status'] == 'cancelling'
                    finish(stream, 'response.cancelled')
                    assert fx.posts == 1 and not effects()
                else:
                    choice = next(o['index'] for o in decision['options'] if o['choice'] == 'once')
                    ack = json_request(server, 'POST', f'/v1/sessions/{sid}/approval', **auth, payload={
                        'response_id': rid, 'approval_id': decision['approval_id'], 'choice': choice,
                    })
                    assert ack['outcome'] == 'accepted'
                    assert text_of(finish(stream, 'response.completed')) == fx.attach_answer
                    assert fx.posts == 2 and effects() == [0x20]
                    fx.assert_attachments(fx.requests[1])
            with send(server, ATTACH_PROMPT, refs=refs, agent=fx.agent) as retry:
                rejected(retry, {410}, r'upload')
            assert fx.posts == (1 if cancel else 2) and not effects()


def unsupported_controls(binary):
    for bearer in (True, False):
        with Fixture() as fx, fx.serve(binary, profile=False, auth=bearer) as server:
            caps = capabilities(server, bearer=bearer)
            assert caps['max_count'] == caps['max_bytes'] == 0, caps
            assert not caps['mime_types'] and not caps['extensions'], caps
            assert not caps.get('upload_refs'), caps
            with upload(server, 'no-profile.txt', 'text/plain', b'No profile.', bearer=bearer) as r:
                rejected(r, {404}, r'not found|unavailable|unsupported|not supported|disabled')
            with send(server, CHARGE_PROMPT, refs=(MISSING_ID,), bearer=bearer) as r:
                rejected(r, {400, 403, 404}, r'upload|attachment|one user text message')
            with send(server, CHARGE_PROMPT, inline=(INLINE_FILE,), bearer=bearer) as r:
                rejected(r, {400, 403, 404, 415}, r'upload|attachment|unsupported|user text message')
            assert fx.posts == 0
            with send(server, PLAIN_PROMPT, bearer=bearer) as r:
                assert text_of(finish(events(r), 'response.completed')) == PLAIN_REPLY
            assert fx.posts == 1, 'normal no-agent text turn changed'


def main():
    assert len(sys.argv) == 2, 'usage: test_web_uploads_controls.py /absolute/path/to/term-llm'
    binary = Path(sys.argv[1])
    assert binary.is_absolute() and binary.is_file(), binary
    supported_controls(binary)
    approval_controls(binary)
    unsupported_controls(binary)
    print('Upload controls passed: bounded staging, fail-closed admission, exact attachment turn, approval/cancel, unchanged no-agent mode')


if __name__ == '__main__':
    main()
