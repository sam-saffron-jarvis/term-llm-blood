#!/usr/bin/env python3
"""Exercise the embedded client's mounted HTTP contract, not its rendering."""

from contextlib import closing
import json
from pathlib import Path
import re
import socket
import sys
from threading import Event

from completions_fixture import Scenario


BASE = "/team/rejoin"
TOKEN = "synthetic-client-token"
CLIENT = "client-message"
FIRST = "visible before reload"
TAIL = " and recovered after reload"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
EVENTS = {**BEARER, "Accept": "text/event-stream"}


def bootstrap(app, path):
    status, headers, body = app.request("GET", path, headers=BEARER)
    assert status == 200 and headers["content-type"].startswith("text/html"), (path, status)
    assert f'<base href="{BASE}/">'.encode() in body, path
    prefix = re.search(rb'window\.TERM_LLM_UI_PREFIX=("[^"\n]*");', body)
    assert prefix is not None and json.loads(prefix[1]) == BASE, path
    assert b"window.TERM_LLM_SHELL_AUTHORIZED=true;" in body, path
    return json.loads(prefix[1]) + "/v1"


def read_json(app, path):
    status, headers, body = app.request("GET", path, headers=BEARER)
    assert status == 200, (path, status, body[:300])
    assert headers["content-type"].startswith("application/json"), (path, headers)
    return json.loads(body)


SIDEBAR_QUERY = "filter=sidebar&limit=30&include_archived=0"


def startup_reads(app, api, expected_sid=None):
    # Blood advertises neither projects nor a viewer identity. Follow the
    # embedded client's capabilities -> providers + session-list dependency.
    paths = (api + "/capabilities", api + "/providers", f"{api}/sessions?{SIDEBAR_QUERY}")
    caps, providers, sidebar = (read_json(app, path) for path in paths)
    assert caps["projects"]["enabled"] is False and not caps.get("viewer"), caps
    assert caps["event_feed"]["sse"] is False, caps
    provider, = providers["data"]
    assert provider["name"] == "ollama" and provider["default_model"] == "tiny", providers
    expected_ids = [expected_sid] if expected_sid else []
    assert [row["id"] for row in sidebar["sessions"]] == expected_ids, sidebar
    for path in paths:
        status, _, _ = app.request("GET", path)
        assert status == 401, (path, status)
        status, _, _ = app.request("GET", path, headers={**BEARER, "Origin": "http://127.0.0.1:1"})
        assert status == 403, (path, status)


def sse(response):
    """Yield complete numbered data frames, or (None, None) for unnumbered DONE."""
    assert response.status == 200, response.status
    assert response.headers.get_content_type() == "text/event-stream", response.headers
    fields = {}
    for line in iter(response.readline, b""):
        if line.startswith(b":"):
            continue
        key, sep, value = line.rstrip(b"\r\n").partition(b":")
        if sep:
            fields[key] = value.lstrip(b" ")
        elif not line.strip() and fields:
            if fields[b"data"] == b"[DONE]":
                assert b"id" not in fields, fields
                yield None, None
            else:
                seq = int(fields[b"id"])
                event = json.loads(fields[b"data"])
                assert seq == event["sequence_number"] and event["run_epoch"] == 1, event
                assert fields[b"event"].decode() == event["type"], fields
                yield seq, event
            fields.clear()
    assert not fields, "incomplete SSE frame at EOF"


def assert_controls(state):
    for key in ("activity", "current_plan", "goal"):
        assert state[key] is None, (key, state)
    for key in ("mcp_enabled", "mcp_servers", "pending_steering", "unsent_steering"):
        assert state[key] == [], (key, state)
    assert state["can_stop_background"] is False, state
    policy = state["approval_policy"]
    for key in ("approval_actions", "controls_available", "guardian_available", "guardian_auto_suspended"):
        assert policy[key] is False, (key, policy)
    assert policy["default_mode"] == policy["requested_mode"] == "auto", policy
    assert policy["effective_mode"] == "prompt", policy
    steering = state["steering"]
    assert steering["protocol"] == 1 and steering["can_rush"] is False, steering
    if state["active_run"]:
        assert steering["can_steer"] is True and "unavailable_reason" not in steering, steering
    else:
        assert steering["can_steer"] is False and steering["unavailable_reason"] == "run_not_consuming", steering


def assert_snapshot(view, sid, rid, started_at, status, text):
    for key, value in {
        "id": rid, "object": "response", "session_id": sid, "status": status,
        "started_at": started_at, "provider": "ollama", "model": "tiny",
        "client_message_id": CLIENT, "run_epoch": 1, "previous_response_id": "",
    }.items():
        assert view[key] == value, (key, view)
    assert type(view["created"]) is int and view["created"] == started_at // 1000, view
    recovery = view["recovery"]
    cursor = recovery["sequence_number"]
    assert type(cursor) is int and cursor == view["last_sequence_number"], recovery
    assert recovery["min_replay_after"] == 0, recovery
    message, = recovery["messages"]
    for key, value in {
        "id": f"msg_{rid}", "role": "assistant", "content": text,
        "responseId": rid, "response_id": rid,
    }.items():
        assert message[key] == value, (key, message)
    assert type(message["created"]) is int and message["created"] > 0, message
    assert message["status"] == status, message
    return cursor


def chunk(delta, finish=None):
    event = {
        "id": "fixture-replay-client", "object": "chat.completion.chunk", "created": 1,
        "model": "tiny", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(event) + "\n\n").encode()


def check(binary):
    release = Event()
    sent_tail = Event()
    first = chunk({"role": "assistant", "content": FIRST})
    tail = chunk({"content": TAIL}) + chunk({}, "stop") + b"data: [DONE]\n\n"

    def respond(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", str(len(first) + len(tail)))
        handler.end_headers()
        handler.wfile.write(first)
        handler.wfile.flush()
        if release.wait(timeout=25):
            handler.wfile.write(tail)
            handler.wfile.flush()
            sent_tail.set()

    with Scenario(binary, modes=("web",), base=BASE, flags=("--token", TOKEN), respond=respond) as app:
        try:
            api = bootstrap(app, BASE + "/")
            assert not app.posts, "loading the shell should not start inference"
            payload = {
                "stream": True, "include_server_tools": True, "no_project": True,
                "client_message_id": CLIENT,
                "input": [{"type": "message", "role": "user", "content": "reload this answer",
                           "client_message_id": CLIENT}],
            }
            conn, response = app.open("POST", api + "/responses", payload, headers=EVENTS)
            with closing(conn), closing(response):
                original_sid = response.getheader("X-Session-ID")
                original_rid = response.getheader("X-Response-ID")
                number = response.getheader("X-Session-Number")
                assert original_sid and original_rid, (response.status, response.headers)
                assert number and re.fullmatch(r"[1-9][0-9]*", number), response.headers
                for seq, event in sse(response):
                    assert event is not None, "original stream ended before the first delta"
                    if event["type"] == "response.output_text.delta":
                        assert event["delta"] == FIRST, event
                        first_cursor = seq
                        break
                else:
                    raise AssertionError("no initial delta")
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)

            # Reload the actual route written by the browser after admission.
            # Startup has the number and bearer, not the canonical SID or RID.
            assert bootstrap(app, f"{BASE}/chat/{number}") == api
            startup_reads(app, api, expected_sid=original_sid)
            selection = (f"{api}/sessions?selected_only=1&include_transcript=1"
                         "&include_widget_status=1&selected_session=")
            numbered_path = selection + number
            resolved = read_json(app, numbered_path)
            sid = resolved["selected_session"]["id"]
            assert sid == original_sid and sid != number, resolved
            assert resolved["selected_session"]["number"] == int(number), resolved
            session_path = f"{api}/sessions/{sid}/state"
            state = read_json(app, session_path)
            assert state["active_run"] is True and state["run_epoch"] == 1, state
            assert state["client_message_id"] == CLIENT, state
            assert state["provider"] == "ollama" and state["model"] == "tiny", state
            # Matching Go, the user message is saved before the first model call.
            assert state["transcript_rev"] == 1 and state.get("lastResponseId", "").startswith("resp_msg_"), state
            assert_controls(state)
            started_at = state["started_at"]
            assert type(started_at) is int and started_at > 0, state
            rid = state["active_response_id"]
            assert rid == original_rid, state

            selected_path = selection + sid
            selected = read_json(app, selected_path)
            assert selected == resolved, (selected, resolved)
            assert selected["selected_session"]["id"] == sid, selected
            assert selected["sessions"] == [] and selected["widget_status"]["widgets"] == [], selected
            transcript = selected["selected_transcript"]
            assert transcript["index"]["rev"] == transcript["bodies"]["rev"] == 1, transcript
            user_only = transcript["bodies"]["messages"]
            assert len(user_only) == 1 and user_only[0]["role"] == "user" and user_only[0]["client_message_id"] == CLIENT, transcript
            for path in (numbered_path, selected_path):
                status, _, _ = app.request("GET", path)
                assert status == 401, (path, status)
                for wrong_owner in ("different-session", number, ""):
                    status, _, _ = app.request("GET", path, headers={
                        **BEARER, "X-Term-LLM-Session-ID": wrong_owner,
                    })
                    assert status == 404, (path, status)
            status, _, body = app.request("GET", numbered_path, headers={
                **BEARER, "X-Term-LLM-Session-ID": sid,
            })
            assert status == 200 and json.loads(body) == resolved, status
            status, _, _ = app.request("GET", selection + str(int(number) + 1), headers=BEARER)
            assert status == 404, status
            assert not release.is_set() and not sent_tail.is_set()

            run_path = f"{api}/responses/{rid}"
            active = read_json(app, run_path)
            cursor = assert_snapshot(active, sid, rid, started_at, "in_progress", FIRST)
            assert cursor >= first_cursor and not sent_tail.is_set(), active

            conn, response = app.open("GET", f"{run_path}/events?after={cursor}", headers=EVENTS)
            with closing(conn), closing(response):
                assert response.status == 200, response.status
                assert response.getheader("X-Term-LLM-Response-Status") == "in_progress", response.headers
                assert response.getheader("X-Term-LLM-Replay-Through") == str(cursor), response.headers
                assert not release.is_set() and not sent_tail.is_set()
                release.set()
                frames = list(sse(response))
            assert sent_tail.wait(timeout=1), "fixture did not finish sending the released tail"
            assert frames and frames[-1] == (None, None) and frames.count((None, None)) == 1, frames
            events = [event for _, event in frames[:-1]]
            sequences = [seq for seq, _ in frames[:-1]]
            assert sequences and sequences == list(range(cursor + 1, cursor + 1 + len(events))), frames
            assert "".join(event["delta"] for event in events
                           if event["type"] == "response.output_text.delta") == TAIL, events
            completion, = [event for event in events if event["type"] == "response.completed"]
            assert completion["response"]["id"] == rid, completion

            terminal = read_json(app, run_path)
            cursor = assert_snapshot(terminal, sid, rid, started_at, "completed", FIRST + TAIL)
            assert cursor == frames[-2][0], terminal
            idle = read_json(app, session_path)
            assert idle["active_run"] is False and not idle.get("active_response_id"), idle
            assert idle["lastResponseId"] == rid and idle["transcript_rev"] == 2, idle
            assert idle["provider"] == "ollama" and idle["model"] == "tiny", idle
            assert_controls(idle)
            sidebar = read_json(app, f"{api}/sessions?{SIDEBAR_QUERY}")
            assert [row["id"] for row in sidebar["sessions"]] == [sid], sidebar
            assert len(app.posts) == 1, "recovery started a second provider request"
        finally:
            release.set()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: mounted bearer-authenticated client bootstrap and recovery HTTP shape")
