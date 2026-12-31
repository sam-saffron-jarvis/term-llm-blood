import sys

from web_chat_fixture import Chat


def assert_state(c, sid, response_id, revision):
    state = c.get(f"/v1/sessions/{sid}/state")
    assert state["lastResponseId"] == response_id, state
    assert state["transcript_rev"] == revision, state
    assert state["active_run"] is False, state
    assert state["provider"] == "ollama", state
    assert state["model"] == "tiny", state


def main():
    with Chat(sys.argv[1]) as c:
        status, headers, body = c.send("First message")
        assert status == 200, (status, body)
        sid = headers["x-session-id"]
        first = headers["x-response-id"]
        assert sid and first, headers
        assert_state(c, sid, first, 2)

        status, headers, body = c.send("Follow-up message", sid=sid, previous=first)
        assert status == 200, (status, body)
        second = headers["x-response-id"]
        assert second and second != first, headers
        assert_state(c, sid, second, 4)


if __name__ == "__main__":
    main()
