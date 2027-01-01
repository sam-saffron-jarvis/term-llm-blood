#!/usr/bin/env python3
"""Exercise the durable-session/volatile-attachment boundary on a real executable."""

import argparse
import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

from web_agent_parity import completion, frame_stream, http, json_ok, request_body
from web_uploads_fixture import ATTACH_PROMPT, CONTINUE_PROMPT, Fixture
from web_uploads_parity import send_attachments, upload


def selected_route(sid):
    return ('/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1'
            f'&selected_session={quote(sid, safe="")}')


def transcript(server, fx, sid):
    with http(server, fx, 'GET', selected_route(sid)) as response:
        selected = json_ok(response)
    assert (selected['selected_session']['id'], selected['selected_session']['agent']) == (sid, fx.agent)
    messages = selected['selected_transcript']['bodies']['messages']
    assert [message['role'] for message in messages] == ['user', 'assistant'], 'duplicated transcript'
    return messages


def verify_metadata(fx, sid, rid, ids):
    db = Path(fx.env['XDG_DATA_HOME']) / 'term-llm-blood' / 'web.sqlite3'
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        row = conn.execute('SELECT value FROM metadata WHERE key = ?',
                           (f'blood.web.attachments.{sid}.{rid}',)).fetchone()
    assert row is not None, 'missing durable attachment metadata'
    assert json.loads(row[0]) == {'attachments': [
        {'upload_id': ident, 'filename': path.name, 'media_type': mime, 'size_bytes': len(data)}
        for ident, path, mime, data in zip(ids, (fx.text_path, fx.image_path),
                                          (fx.text_type, fx.image_type), (fx.text_bytes, fx.image_bytes),
                                          strict=True)
    ], 'prompt_index': 2}, 'attachment metadata component stored more than names/types/lengths/IDs'
    # Inspect SQLite bytes (including sidecars, if any). The synthetic assistant
    # answer legitimately quotes one marker, but never the independent last line
    # or the exact image. User-supplied bytes must not be persisted for replay.
    for file in db.parent.glob('web.sqlite3*'):
        raw = file.read_bytes()
        assert fx.text_bytes.splitlines()[-1] not in raw, 'text upload was persisted'
        assert fx.image_bytes not in raw and base64.b64encode(fx.image_bytes) not in raw, 'PNG upload was persisted'


def exercise(binary):
    with Fixture(config_extra='sessions: {enabled: true}\n') as fx:
        with fx.serve(binary) as server:
            ids = []
            for path, mime in ((fx.text_path, fx.text_type), (fx.image_path, fx.image_type)):
                status, raw = upload(server, fx, path, mime)
                assert status == 201, (status, raw)
                ids.append(json.loads(raw)['upload_id'])
            with send_attachments(server, fx, ids) as response:
                sid, rid = response.getheader('X-Session-Id'), response.getheader('X-Response-Id')
                assert sid and rid
                assert completion(frame_stream(response)) == fx.attach_answer
            fx.assert_attachments(fx.wait_posts(1)[0])
            before = transcript(server, fx, sid)
            image, = [part for part in before[0]['parts'] if part['type'] == 'image']
            assert image['image_url'] == 'data:image/png;base64,' + base64.b64encode(fx.image_bytes).decode()
        verify_metadata(fx, sid, rid, ids)

        # Same authorized profile, workspace and store. A new process must
        # preserve the logical turn, but cannot hydrate either upload.
        with fx.serve(binary) as restarted:
            after = transcript(restarted, fx, sid)
            assert [m['id'] for m in before] == [m['id'] for m in after]
            assert before[1] == after[1], 'committed answer changed after restart'
            parts = after[0]['parts']
            labels = {(p['filename'], p['mime_type'], p['size_bytes']) for p in parts if 'filename' in p}
            assert labels == {(fx.text_path.name, fx.text_type, len(fx.text_bytes)),
                              (fx.image_path.name, fx.image_type, len(fx.image_bytes))}
            files = [p for p in parts if 'filename' in p]
            assert all(p['type'] == 'file' and p['kind'] == 'upload' and not p.get('file_url') for p in files)
            assert not any(p.get('image_url') for p in parts), 'stale preview is still being served'
            assert any(p.get('text') == ATTACH_PROMPT for p in parts)
            assert any('no longer available' in p.get('text', '').lower() for p in parts)

            body, key = request_body(fx.agent, CONTINUE_PROMPT, previous=rid)
            with http(restarted, fx, 'POST', '/v1/responses', body=body, sid=sid, request_id=key) as response:
                raw = response.read(8192)
                assert response.status == 410, (response.status, raw)
                message = json.loads(raw)['error']['message'].lower()
                assert 'attachment' in message and 'new chat' in message, message
            assert fx.posts == 1, 'expired history reached the provider'
            assert transcript(restarted, fx, sid) == after, 'failed continuation modified the transcript'
        fx.assert_clean()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file():
        parser.error('provide an absolute executable path')
    exercise(args.binary)
    print('Upload restart: metadata survives, upload bytes stay volatile, continuation refuses before the provider')


if __name__ == '__main__':
    main()
