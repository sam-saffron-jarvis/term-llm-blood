"""Voice requires both explicit opt-in and server-side bearer auth."""

import sys

from voice_fixture import SDP, Voice


SESSIONS = '/v1/live/sessions'
OFFER = {'sdp': SDP}


def main(binary):
    with Voice(binary, enabled=False, auth=True) as v:
        status, _ = v.call('POST', SESSIONS, OFFER)
        assert status == 404, ('disabled live POST', status)
        assert not v.seen, 'disabled live contacted upstream'

    with Voice(binary, enabled=True, auth=False) as v:
        status, _ = v.call('POST', SESSIONS, OFFER, auth=False)
        assert status == 404, ('live POST on a no-auth server', status)
        assert not v.seen, 'live on a no-auth server contacted upstream'

    with Voice(binary, enabled=True, auth=True) as v:
        status, _ = v.call('POST', SESSIONS, OFFER, auth=False)
        assert status == 401, ('live POST without bearer', status)
        assert not v.seen, 'missing bearer reached upstream'

        status, answer = v.call('POST', SESSIONS, OFFER)
        assert status == 200, ('live POST with bearer', status)
        assert isinstance(answer, dict)
        assert answer.get('sdp') == SDP
        assert answer.get('transport') == 'webrtc'
        for key in ('session_id', 'live_id'):
            assert isinstance(answer.get(key), str) and answer[key], key
        assert len(v.seen) == 1, 'expected one synthetic upstream call'

    # Configured voice is not proof of provider readiness: a malformed
    # upstream answer must not be reported as a successfully started session.
    with Voice(binary, enabled=True, auth=True, mode='bad') as v:
        status, answer = v.call('POST', SESSIONS, OFFER)
        assert 500 <= status < 600, ('malformed upstream answer', status)
        assert len(v.seen) == 1, 'expected one synthetic upstream call'
        if isinstance(answer, dict):
            assert not answer.get('sdp') and not answer.get('live_id')
            assert not answer.get('provider_ready')


if __name__ == '__main__':
    main(sys.argv[1])
