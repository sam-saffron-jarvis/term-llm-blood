"""Failed live negotiation must not retry, expose payloads, or retain slots."""

import json
import sys
from urllib.parse import quote

from voice_fixture import SDP, Voice


SESSIONS = '/v1/live/sessions'
# Include this synthetic marker in both upstream failure bodies in the fixture.
UPSTREAM_MARKER = 'a24-private-upstream-body'


def main(binary):
    with Voice(binary, mode='bad') as v:
        for mode in ('bad', 'busy'):
            v.mode = mode
            for i in range(10):
                case = f'{mode} call {i + 1}'
                before = len(v.seen)
                status, body = v.call('POST', SESSIONS, {'sdp': SDP})
                assert status == 502, (case, status)
                assert len(v.seen) == before + 1, (case, len(v.seen) - before)
                text = json.dumps(body)
                for label, marker in (
                    ('upstream body', UPSTREAM_MARKER),
                    ('offer SDP', 'a=rtpmap:111 opus/48000/2'),
                    ('upstream key', v.key),
                    ('web token', v.token),
                ):
                    assert not marker or marker not in text, (case, label)

        # Use the same server so a fresh process cannot hide leaked slots.
        v.mode = 'ok'
        status, body = v.call('POST', SESSIONS, {'sdp': SDP})
        assert status == 200, ('normal control', status)
        assert len(v.seen) == 21, ('normal control', len(v.seen))
        assert body['sdp'] == SDP
        assert body['transport'] == 'webrtc'
        assert body['session_id'] and body['live_id']
        status, ended = v.call('DELETE', SESSIONS + '/' + quote(body['live_id'], safe=''))
        assert status == 200, ('end control', status)
        assert ended['status'] == 'ended' and ended['live_id'] == body['live_id']
        assert len(v.seen) == 21, ('end control', len(v.seen))


if __name__ == '__main__':
    main(sys.argv[1])
