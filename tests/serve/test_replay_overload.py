"""A full Web SSE transport rejects before provider or client-ID admission."""

from contextlib import ExitStack, closing
import http.client
import json
import socket
import sys
import time

from web_replay_fixture import Scenario


def post(client):
    return {"stream": True, "client_message_id": client, "input": client}


def blocked_stream(stack, app, method, path, body=None):
    conn = stack.enter_context(closing(http.client.HTTPConnection("127.0.0.1", app.port, timeout=8)))
    sock = socket.socket()
    conn.sock = sock
    # Constrain the receive window before the handshake, then read only headers.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.settimeout(8)
    sock.connect(("127.0.0.1", app.port))
    headers = {"Content-Type": "application/json"} if body else {}
    conn.request(method, app.base + path, json.dumps(body) if body else None, headers)
    response = stack.enter_context(conn.getresponse())
    assert response.status == 200, response.status
    return response


def request(app, method, path, body=None):
    conn, response = app.request(method, path, body)
    with closing(conn), response:
        return response.status, response.read()


def check(exe):
    path = "/v1/responses"
    with Scenario(exe) as app:
        with ExitStack() as stalled:
            first = blocked_stream(stalled, app, "POST", path, post("fill-slots"))
            rid = first.getheader("X-Response-ID")
            turn = app.next_request()
            for _ in range(3):
                blocked_stream(stalled, app, "GET", f"{path}/{rid}/events?after=0")
            # This remains under the assistant text ceiling. Each control byte
            # expands on the SSE wire, in both the deltas and terminal answer.
            for _ in range(42):
                turn.send("\x01" * 4096)
            turn.finish()
            assert request(app, "GET", "/v1/sessions")[0] == 200
            done_deadline = time.monotonic() + 5
            while True:
                status, body = request(app, "GET", f"{path}/{rid}")
                assert status == 200, (status, body[:500])
                state = json.loads(body)
                if state["status"] == "completed" or time.monotonic() >= done_deadline:
                    break
                time.sleep(0.02)
            assert state["status"] == "completed", (state["status"], state["last_sequence_number"])
            del state, body
            conn, response = app.request("POST", path, post("retry-me"))
            with closing(conn), response:
                assert response.status == 503, response.status
                response.read()
            assert len(app.posts) == 1, app.posts

        # A second request with the exact same client ID must be admitted once
        # the stalled subscribers have closed, without an intervening restart.
        # Wait for the event loop to notice the closes. Only transport 503 is
        # retryable here; a consumed ID (409) fails the assertion below.
        deadline = time.monotonic() + 5
        while True:
            conn, response = app.request("POST", path, post("retry-me"))
            if response.status != 503 or time.monotonic() >= deadline:
                break
            with closing(conn), response:
                response.read()
            time.sleep(0.02)
        with closing(conn), response:
            assert response.status == 200, response.status
            turn = app.next_request()
            assert turn.body["messages"][-1]["content"] == "retry-me", turn.body
            turn.send("accepted once")
            turn.finish()
            assert b'"type":"response.completed"' in response.read(65536)
        assert len(app.posts) == 2, app.posts
    print("OK: overloaded Web POST made no upstream call and its client ID could be retried")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_replay_overload.py /absolute/path/to/term-llm")
    check(sys.argv[1])
