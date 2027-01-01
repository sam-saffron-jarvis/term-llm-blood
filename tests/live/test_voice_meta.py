import json
import sys

from voice_fixture import SDP, Voice


def main():
    route = '/v1/live/sessions'
    session_id = 'voice-meta-shared'
    with Voice(sys.argv[1]) as v:
        def check_response(status, body, fields):
            assert status == 200, f'expected HTTP 200, got {status}'
            assert isinstance(body, dict), 'expected a JSON object'
            assert set(body) == fields, 'unexpected response fields'
            encoded = json.dumps(body)
            assert v.key not in encoded, 'provider key exposed'
            assert v.token not in encoded, 'web bearer exposed'

        live_ids = []
        for expected_calls in (1, 2):
            status, body = v.call('POST', route, {'sdp': SDP, 'session_id': session_id})
            check_response(status, body, {'sdp', 'session_id', 'live_id', 'transport'})
            assert body['sdp'] == SDP, 'unexpected answer SDP'
            assert body['session_id'] == session_id, 'session ID changed'
            assert body['transport'] == 'webrtc', 'unexpected transport'
            live_id = body['live_id']
            assert isinstance(live_id, str) and live_id, 'missing live ID'
            assert live_id not in live_ids, 'calls sharing a session ID reused a live ID'
            live_ids.append(live_id)
            assert len(v.seen) == expected_calls, 'expected one upstream request per POST'

        for live_id in live_ids:
            status, body = v.call('DELETE', f'{route}/{live_id}')
            check_response(status, body, {'status', 'live_id'})
            assert body == {'status': 'ended', 'live_id': live_id}, 'wrong call ended'
            assert len(v.seen) == 2, 'DELETE made an upstream request'


if __name__ == '__main__':
    main()
