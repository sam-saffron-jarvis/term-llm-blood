import sys

from voice_fixture import SDP, Voice


SESSIONS = '/v1/live/sessions'


def test_voice_bad(binary):
    with Voice(binary) as voice:
        for label, body in (
            ('malformed SDP', {'sdp': 'not an SDP offer'}),
            ('unsupported audio_transport', {'sdp': SDP, 'audio_transport': 'http_pcm'}),
        ):
            status, _ = voice.call('POST', SESSIONS, body)
            assert status == 400, (label, status)
            assert not voice.seen, f'{label} reached the fake upstream'

        status, answer = voice.call('POST', SESSIONS, {'sdp': SDP})
        assert status == 200, ('healthy WebRTC offer', status)
        assert answer['sdp'] == SDP
        assert answer['transport'] == 'webrtc'
        assert answer['session_id'] and answer['live_id']
        assert len(voice.seen) == 1


if __name__ == '__main__':
    test_voice_bad(sys.argv[1])
