import json
import sys

from web_fixture import Web


def get_json(web, path):
    status, _, body = web.get(path)
    assert status == 200, (path, status, body)
    return json.loads(body)


with Web(sys.argv[1]) as web:
    sidebar = get_json(web, "/ui/v1/sidebar")
    assert sidebar["groups"] == [], sidebar
    assert sidebar["recent_sessions"] == [], sidebar
    assert sidebar["recent_next_cursor"] == "", sidebar

    sessions = get_json(web, "/ui/v1/sessions")
    assert sessions["sessions"] == [], sessions
    assert sessions["selected_session"] is None, sessions
    assert sessions.get("selected_transcript") is None, sessions

    for path in ("/ui/v1/sessions/status", "/ui/v1/sessions/status?ids=missing-session"):
        status = get_json(web, path)
        assert status["sessions"] == [], (path, status)
