#!/usr/bin/env python3
"""Real executable differential: web_uploads_parity.py ABS_BINARY go|previous|current.

Drive the native browser wire operations at /chat, not Chromium itself (see
the web uploads browser test). The fixtures, named profile, bytes, and operations are the
same. Go and the current build must deliver both attachments to the local provider and retain
that turn on continuation. The previous build must fail before any provider POST, while still
supporting a plain message to the same named agent.
"""

import argparse
import json
from pathlib import Path
import re
from urllib.parse import quote

from web_agent_fixture import SYSTEM, text_content
from web_agent_parity import completion, frame_stream, http, json_ok, request_body
from web_uploads_fixture import ATTACH_PROMPT, CONTINUE_PROMPT, Fixture


PLAIN_PROMPT = 'Check that this named agent still answers without attachments.'
PLAIN_ANSWER = 'The named agent answered the plain control.'
UPLOAD_ID = re.compile(r'upl_[A-Za-z0-9_-]{43}')


def upload(server, fx, path, media_type):
    data = path.read_bytes()
    conn = server.connect()
    try:
        conn.request('POST', '/chat/uploads', data, {
            'Authorization': f'Bearer {fx.token}',
            'Content-Type': media_type,
            'X-Term-LLM-Upload-Filename': quote(path.name, safe=''),
        })
        with conn.getresponse() as response:
            return response.status, response.read(4096)
    finally:
        conn.close()


def send_attachments(server, fx, ids):
    body, key = request_body(fx.agent, ATTACH_PROMPT)
    # Pinned run-engine.ts sends the references first, followed by input_text.
    body['input'][0]['content'] = [
        *({'type': 'input_upload', 'upload_id': ident} for ident in ids),
        {'type': 'input_text', 'text': ATTACH_PROMPT},
    ]
    return http(server, fx, 'POST', '/v1/responses', body=body, request_id=key)


def exercise(server, fx, mode):
    with http(server, fx, 'GET', '/v1/capabilities') as response:
        caps = json_ok(response)['attachments']
    if mode == 'previous':
        assert caps['max_count'] == 0 and not caps.get('upload_refs'), caps
    else:
        assert caps['max_count'] >= 2 and caps['upload_refs']['version'] == 1, caps

    files = ((fx.text_path, fx.text_type), (fx.image_path, fx.image_type))
    assert [path.read_bytes() for path, _ in files] == [fx.text_bytes, fx.image_bytes]
    uploads = [upload(server, fx, path, media_type) for path, media_type in files]
    assert not fx.requests, 'selecting files contacted the provider before Send'
    if mode == 'previous':
        assert [status for status, _ in uploads] == [404, 404], uploads
        # Uploads issued no IDs, so use well-shaped placeholders to probe the
        # identical Responses input shape independently of the missing route.
        with send_attachments(server, fx, ['upl_' + 'A' * 43, 'upl_' + 'B' * 43]) as response:
            raw = response.read(4096)
            assert response.status == 400 and b'Expected one user text message' in raw, (
                response.status, raw)
        assert not fx.requests, 'rejected attachment turn contacted the provider'
        body, key = request_body(fx.agent, PLAIN_PROMPT)
        with http(server, fx, 'POST', '/v1/responses', body=body, request_id=key) as response:
            assert completion(frame_stream(response)) == PLAIN_ANSWER
        assert len(fx.requests) == 1, 'plain named-agent control must generate exactly one POST'
        print('previous: raw upload 404 twice; input_upload turn 400 with 0 attachment provider POSTs; '
              'plain named-agent control completed with 1 provider POST')
        return

    ids = []
    for (path, media_type), (status, raw) in zip(files, uploads, strict=True):
        assert status == 201, (status, raw)
        meta = json.loads(raw)
        assert (meta['filename'], meta['media_type'], meta['size_bytes']) == (
            path.name, media_type, path.stat().st_size), 'upload receipt misstates file metadata'
        ident = meta['upload_id']
        assert UPLOAD_ID.fullmatch(ident), 'upload ID is not a browser-recognized reference'
        ids.append(ident)
    assert len(set(ids)) == 2, 'two different files got the same reference'

    with send_attachments(server, fx, ids) as response:
        sid = response.getheader('X-Session-Id')
        rid = response.getheader('X-Response-Id')
        assert completion(frame_stream(response)) == fx.attach_answer
        assert sid and rid, 'attachment turn is missing session/run identity'
    assert len(fx.requests) == 1, 'initial turn must send exactly one provider POST'

    # Drop the original stream and resolve the continuation cursor via the
    # same session as a freshly loaded client would; do not re-upload anything.
    session = '/v1/sessions/' + quote(sid, safe='')
    with http(server, fx, 'GET', session + '/state') as response:
        cursor = json_ok(response).get('lastResponseId')
    assert cursor and (cursor.startswith('resp_msg_') if mode == 'go' else cursor == rid), (
        'committed attachment turn is missing the expected continuation cursor')
    body, key = request_body(fx.agent, CONTINUE_PROMPT, previous=cursor)
    with http(server, fx, 'POST', '/v1/responses', body=body, sid=sid, request_id=key) as response:
        assert completion(frame_stream(response)) == fx.continue_answer
        continued_sid = response.getheader('X-Session-Id')
        # Go omits the session header when supplied by the caller.
        assert continued_sid == sid or (mode == 'go' and continued_sid is None), 'changed session'
        assert response.getheader('X-Response-Id') not in (None, rid), 'continuation did not advance'
    assert len(fx.requests) == 2, 'continued turn must generate exactly one more provider POST'
    wire = 'combined doc+prompt and Go image path hint' if mode == 'go' else 'ordered parts without path hints'
    print(f'{mode}: raw upload 201 twice; provider verified {len(fx.text_bytes)} UTF-8 bytes '
          f'and {len(fx.image_bytes)} original PNG bytes with named profile and ordinary prompt '
          f'in one user turn ({wire}); same-session follow-up retained that turn with no re-upload '
          '(2 provider POSTs total)')


def named_plain_control(body, index):
    assert index == 0, 'rejected attachment requests must not reach the provider'
    users = [text_content(message) for message in body['messages'] if message['role'] == 'user']
    assert users == [PLAIN_PROMPT], 'control did not reach provider as the only user turn'
    assert any(SYSTEM in text_content(m) for m in body['messages'] if m['role'] == 'system'), (
        'plain control did not use the installed named profile')
    return PLAIN_ANSWER


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file():
        parser.error('provide an absolute executable path')
    reply = named_plain_control if args.mode == 'previous' else None
    with Fixture(approval=False, reply=reply) as fx:
        with fx.serve(args.binary, go=args.mode == 'go') as server:
            exercise(server, fx, args.mode)
        fx.assert_clean()


if __name__ == '__main__':
    main()
