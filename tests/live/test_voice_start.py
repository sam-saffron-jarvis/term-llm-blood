import json
import sys
from urllib.parse import quote

from voice_fixture import SDP, Voice


def main(binary):
    sessions = '/v1/live/sessions'
    sid = 'voice-start-synthetic-session'
    # Keep the SDP valid but make an echoed offer distinguishable from the answer.
    offer = SDP.replace('o=- 1 1 ', 'o=- 1 2 ', 1)
    with Voice(binary, model='gpt-live-1', base='/ui') as voice:
        status, response = voice.call('POST', sessions, {'sdp': offer, 'session_id': sid})
        assert status == 200, status
        assert isinstance(response, dict), 'signaling response is not a JSON object'
        assert response.get('sdp') == SDP, 'upstream answer SDP was not preserved'
        assert response.get('session_id') == sid, 'explicit session ID was not echoed'
        assert response.get('transport') == 'webrtc', 'unexpected response transport'
        live_id = response.get('live_id')
        assert isinstance(live_id, str) and live_id.strip(), 'missing live ID'

        assert len(voice.seen) == 1, 'expected one upstream signaling request'
        path, headers, raw = voice.seen[0]
        assert path == '/v1/live/sessions', path
        headers = {name.lower(): value for name, value in headers.items()}
        assert headers.get('authorization') == 'Bearer ' + voice.key, 'wrong upstream bearer'
        assert headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json'
        request = json.loads(raw)
        assert set(request) == {'session', 'transport'}, 'unexpected upstream envelope'
        assert request['transport'] == {'type': 'webrtc', 'sdp': offer}, 'upstream offer changed'
        session = request['session']
        assert isinstance(session, dict), 'upstream session is not a JSON object'
        assert set(session) <= {'model', 'audio', 'instructions'}, 'unexpected upstream session fields'
        assert session.get('model') == 'gpt-live-1', 'wrong upstream model'
        assert session.get('audio') == {'output': {'voice': 'marin'}}, 'wrong upstream audio schema'
        if 'instructions' in session:
            assert isinstance(session['instructions'], str), 'upstream instructions must be a string'

        status, ended = voice.call('DELETE', f'{sessions}/{quote(live_id, safe="")}')
        assert status == 200, status
        assert ended == {'status': 'ended', 'live_id': live_id}, 'wrong teardown response'
        assert len(voice.seen) == 1, 'teardown sent another upstream signaling request'


if __name__ == '__main__':
    main(sys.argv[1])
