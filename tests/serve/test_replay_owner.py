#!/usr/bin/env python3
"""Blood A50: one bearer principal, explicit session binding, and live replay."""

import json
import sys
from contextlib import contextmanager
from urllib.parse import quote, urlencode

from web_replay_fixture import Scenario


def require_status(response, expected, case):
    # An incorrectly admitted SSE subscriber need not reach EOF while the gate is closed.
    assert response.status == expected, (case, response.status, expected)


@contextmanager
def request(scenario, method, path, body=None, headers=None, *, mounted=True):
    connection, response = scenario.request(method, path, body, headers, mounted=mounted)
    try:
        yield response
    finally:
        response.close()
        connection.close()


def data_frames(response):
    for line in iter(response.readline, b""):
        if line.startswith(b"data:"):
            yield line[5:].strip()


def check(executable):
    token = "a50-fake-bearer-token"
    auth = {"Authorization": "Bearer " + token}
    other_sid = "a50-unrelated-session"
    sid_header = "X-Term-LLM-Session-ID"

    with Scenario(executable, token=token) as scenario:
        with request(
            scenario, "POST", "/v1/responses",
            {"stream": True, "input": "Owner check", "client_message_id": "a50-owner-turn"},
            {**auth, "Content-Type": "application/json", "X-Term-LLM-UI-Version": "fixture"},
        ) as initial:
            require_status(initial, 200, "initial stream")
            sid = initial.getheader("X-Session-ID")
            rid = initial.getheader("X-Response-ID")
            assert sid and sid != other_sid and rid, (sid, rid)
            turn = scenario.next_request()
            turn.send("first")
            for data in data_frames(initial):
                assert data != b"[DONE]", "initial stream ended before first delta"
                event = json.loads(data)
                if event["type"] == "response.output_text.delta":
                    assert event["delta"] == "first", event
                    first_seq = event["sequence_number"]
                    break
            else:
                raise AssertionError("initial stream closed before first delta")

        state = "/v1/responses/" + quote(rid, safe="")
        events = state + f"/events?after={first_seq}"
        cancel = state + "/cancel"
        session_state = "/v1/sessions/" + quote(sid, safe="") + "/state"
        routes = (
            ("GET", state, None, {}),
            ("GET", events, None, {}),
            ("POST", cancel, {}, {"Content-Type": "application/json"}),
            ("GET", session_state, None, {}),
        )
        for method, path, body, method_headers in routes:
            for case, headers, mounted, expected in (
                ("no auth", {}, True, 401),
                ("wrong auth", {"Authorization": "Bearer a50-wrong-token"}, True, 401),
                ("wrong SID", {**auth, sid_header: other_sid}, True, 404),
                ("explicit empty SID", {**auth, sid_header: ""}, True, 404),
                ("wrong mount", auth, False, 404),
                ("rejected Origin", {**auth, "Origin": "https://foreign.invalid"}, True, 403),
            ):
                with request(scenario, method, path, body, {**method_headers, **headers},
                             mounted=mounted) as response:
                    require_status(response, expected, (case, method, path))

            # The query names the genuine SID, but cannot replace an explicit conflicting header.
            selected = path + ("&" if "?" in path else "?") + urlencode({"selected_session": sid})
            headers = {**method_headers, **auth, sid_header: other_sid}
            with request(scenario, method, selected, body, headers) as response:
                require_status(response, 404, ("conflicting SID plus selected_session", method, path))

        for method, path, allow in (("HEAD", events, "GET"), ("POST", state, "GET"),
                                    ("GET", cancel, "POST"), ("POST", session_state, "GET")):
            with request(scenario, method, path, headers=auth) as response:
                require_status(response, 405, (method, path))
                assert response.getheader("Allow") == allow, (method, path, response.headers)
        for path in (state + "/unknown", "/v1/responses/unknown/events"):
            with request(scenario, "GET", path, headers=auth) as response:
                require_status(response, 404, path)

        with request(scenario, "GET", state, headers={**auth, sid_header: sid}) as response:
            require_status(response, 200, "matching SID")
            live = json.load(response)
            assert (live["id"], live["session_id"], live["status"]) == (rid, sid, "in_progress"), live
            assert live["last_sequence_number"] == first_seq, live
        assert not turn.peer_closed.is_set(), "the denied probes stopped upstream"

        # The existing browser uses the same bearer principal without a session header.
        with request(scenario, "GET", session_state, headers=auth) as response:
            require_status(response, 200, "browser session state")
            active = json.load(response)
            assert active["active_run"] is True and active["active_response_id"] == rid, active
        with request(scenario, "GET", events, headers=auth) as response:
            require_status(response, 200, "authorized reconnect without SID")
            assert response.getheader("X-Term-LLM-Response-Status") == "in_progress"
            turn.send(" second")
            turn.finish()
            frames = list(data_frames(response))
        assert frames and frames[-1] == b"[DONE]" and frames.count(b"[DONE]") == 1, frames
        replayed = [json.loads(frame) for frame in frames[:-1]]
        deltas = [event["delta"] for event in replayed if event["type"] == "response.output_text.delta"]
        assert "".join(deltas) == " second", deltas
        assert sum(event["type"] == "response.completed" for event in replayed) == 1, replayed
        assert not any(event["type"] == "response.cancelled" for event in replayed), replayed

        with request(scenario, "GET", state, headers=auth) as response:
            require_status(response, 200, "completed state without SID")
            terminal = json.load(response)
            assert (terminal["id"], terminal["session_id"], terminal["status"]) == (rid, sid, "completed"), terminal
        assert len(scenario.posts) == 1, "reconnect must not invoke upstream again"


if __name__ == "__main__":
    check(sys.argv[1])
    print("A50 owner: denied probes leave the single authorized run intact")
