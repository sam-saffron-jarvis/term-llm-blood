"""A provider 503 ends the SSE stream without leaking or saving a reply."""

import json
import sys

from web_chat_fixture import Chat


def main():
    with Chat(sys.argv[1]) as c:
        status, headers, body = c.send("first prompt")
        assert status == 200 and b"response.completed" in body, body
        sid = headers["x-session-id"]
        path = f"/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}"
        before = c.get(path)["selected_transcript"]["bodies"]["messages"]
        saved = [message for message in before if message["role"] == "assistant"]
        assert len(saved) == 1, before

        c.answers = [503]
        post_count = len(c.posts)
        status, headers, body = c.send("failing follow-up", sid=sid)
        assert status == 200, (status, body)
        assert headers["content-type"].startswith("text/event-stream"), headers
        assert b"UPSTREAM_PRIVATE_DETAIL" not in body, body
        data = [line[6:] for line in body.splitlines() if line.startswith(b"data: ")]
        assert data and data[-1] == b"[DONE]", body
        events = [json.loads(item)["type"] for item in data[:-1]]
        assert events[-1:] == ["response.failed"], events
        assert events.count("response.failed") == 1, events
        assert "response.completed" not in events, events
        assert "response.output_text.delta" not in events, events
        assert len(c.posts) == post_count + 1, c.posts

        after = c.get(path)["selected_transcript"]["bodies"]["messages"]
        assert [message for message in after if message["role"] == "assistant"] == saved, after


if __name__ == "__main__":
    main()
