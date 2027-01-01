import sys
from urllib.parse import quote

from voice_fixture import SDP, Voice


SESSIONS = "/v1/live/sessions"
START_FIELDS = {"sdp", "session_id", "live_id", "transport"}


def start(voice, active):
    status, result = voice.call("POST", SESSIONS, {"sdp": SDP})
    assert status == 200, (status, result)
    # An exact allowlist excludes recording and transcript fields.
    assert isinstance(result, dict) and result.keys() == START_FIELDS, result
    assert result["transport"] == "webrtc" and result["sdp"] == SDP, result
    assert isinstance(result["session_id"], str) and result["session_id"], result
    live_id = result["live_id"]
    assert isinstance(live_id, str) and live_id and live_id not in active, result
    active.add(live_id)
    return live_id


with Voice(sys.argv[1]) as voice:
    active = set()
    started = [start(voice, active) for _ in range(8)]
    status, result = voice.call("POST", SESSIONS, {"sdp": SDP})
    assert status == 503, (status, result)

    live_id = started[0]
    status, result = voice.call("DELETE", f"{SESSIONS}/{quote(live_id, safe='')}")
    assert (status, result) == (200, {"status": "ended", "live_id": live_id})
    active.remove(live_id)

    start(voice, active)
    status, result = voice.call("POST", SESSIONS, {"sdp": SDP})
    assert status == 503, (status, result)
