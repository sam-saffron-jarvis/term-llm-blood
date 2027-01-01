import json
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path

from voice_fixture import SDP, Voice


def multipart_fields(content_type, body):
    headers = f'Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n'
    message = BytesParser(policy=policy.default).parsebytes(headers.encode('ascii') + body)
    assert message.get_content_type() == 'multipart/form-data'
    assert message.is_multipart() and not message.defects
    fields = {}
    for part in message.iter_parts():
        assert not part.defects and not part.is_multipart()
        assert part.get_content_disposition() == 'form-data'
        name = part.get_param('name', header='content-disposition')
        assert name in ('sdp', 'session') and name not in fields
        fields[name] = part.get_payload(decode=True)
    assert set(fields) == {'sdp', 'session'}
    return fields


if __name__ == '__main__':
    instructions = 'Say "hello" in the local voice test.'
    voice = Voice(sys.argv[1], model='gpt-realtime')
    # Voice creates this temporary config for the test subprocess.
    with Path(voice.w.env['TERM_LLM_CONFIG']).open('a', encoding='utf-8') as config:
        config.write(f'  instructions: {json.dumps(instructions)}\n')

    # The shared fixture records POST only; also record attempted upstream DELETE.
    class RecordingHandler(voice.up.RequestHandlerClass):
        def do_DELETE(self):
            voice.seen.append((self.path, {}, b''))
            self.send_response(204)
            self.end_headers()

    voice.up.RequestHandlerClass = RecordingHandler
    with voice as v:
        route = '/v1/live/sessions'
        status, result = v.call('POST', route, {'sdp': SDP})
        assert status == 200, status
        assert result['sdp'] == SDP and result['transport'] == 'webrtc'
        assert isinstance(result['session_id'], str) and result['session_id']
        live_id = result['live_id']
        assert isinstance(live_id, str) and live_id

        assert len(v.seen) == 1
        path, headers, body = v.seen[0]
        assert path == '/v1/realtime/calls', path
        headers = {name.lower(): value for name, value in headers.items()}
        fields = multipart_fields(headers['content-type'], body)
        assert fields['sdp'] == SDP.encode('ascii')
        session = json.loads(fields['session'])
        assert session['type'] == 'realtime' and session['model'] == 'gpt-realtime'
        assert session['instructions'] == instructions
        assert session['output_modalities'] == ['audio']
        output_voice = session['audio']['output']['voice']
        assert isinstance(output_voice, str) and output_voice == 'marin'

        status, ended = v.call('DELETE', f'{route}/{live_id}')
        assert status == 200, status
        assert ended['status'] == 'ended' and ended['live_id'] == live_id
        assert len(v.seen) == 1, 'DELETE must not contact the upstream'
