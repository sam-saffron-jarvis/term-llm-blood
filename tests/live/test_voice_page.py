#!/usr/bin/env python3
"""Exercise the voice page and session lifecycle under an alternate mount."""

import sys
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote

from voice_fixture import SDP, Voice


class PageElements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.elements.setdefault(attrs["id"], []).append((tag, attrs))


def main(binary):
    with Voice(binary, base="/desk") as v:
        status, html = v.call("GET", "/live", auth=True)
        assert status == 200 and isinstance(html, str), "GET /desk/live failed"
        decoded = unescape(html)
        assert v.token not in decoded, "web bearer embedded in voice page"
        assert v.key not in decoded, "upstream API key embedded in voice page"

        page = PageElements()
        page.feed(html)
        page.close()
        for name in ("token", "start", "mute", "stop", "state", "remote", "transcript", "meter"):
            assert len(page.elements.get(name, [])) == 1, f"expected one element with id={name}"
        tag, attrs = page.elements["token"][0]
        assert tag == "input" and attrs.get("type") == "password"
        assert not attrs.get("value"), "bearer input must start empty"
        assert not v.seen, "loading the voice page contacted the upstream"

        sessions = "/v1/live/sessions"
        status, session = v.call("POST", sessions, {"sdp": SDP}, auth=True)
        assert status == 200 and isinstance(session, dict), "mounted session POST failed"
        assert session.get("transport") == "webrtc" and session.get("sdp") == SDP
        for name in ("session_id", "live_id"):
            value = session.get(name)
            assert isinstance(value, str) and value.strip(), f"missing or invalid {name}"
        assert len(v.seen) == 1, "expected one upstream call for the SDP offer"

        live_id = session["live_id"]
        status, ended = v.call("DELETE", f"{sessions}/{quote(live_id, safe='')}", auth=True)
        assert status == 200 and isinstance(ended, dict), "mounted session DELETE failed"
        assert ended.get("status") == "ended" and ended.get("live_id") == live_id
        assert len(v.seen) == 1, "ending the session must stay local"


if __name__ == "__main__":
    main(sys.argv[1])
    print("OK: /desk voice page and mounted session lifecycle")
