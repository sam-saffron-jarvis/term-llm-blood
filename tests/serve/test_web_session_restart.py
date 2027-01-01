"""Resume the same web chat after restarting the server."""

import json
import sys

from web_chat_fixture import Chat


def completed(result, answer):
    status, headers, body = result
    assert status == 200, (status, body)
    data = [line[6:] for line in body.splitlines() if line.startswith(b"data: ")]
    assert data and data[-1] == b"[DONE]", body
    events = [json.loads(item) for item in data[:-1]]
    assert events and events[-1]["type"] == "response.completed", events
    assert "".join(
        event["delta"] for event in events if event["type"] == "response.output_text.delta"
    ) == answer, events
    assert headers["x-response-id"], headers
    return headers


def main():
    prompts = ["Remember that the cat is named Mochi.", "The dog is named Waffles.", "What are their names?"]
    answers = ["I will remember Mochi.", "I will remember Waffles too.", "Mochi and Waffles."]
    with Chat(sys.argv[1]) as c:
        c.answers = answers.copy()
        first = completed(c.send(prompts[0]), answers[0])
        sid = first["x-session-id"]
        assert sid, first
        second = completed(c.send(prompts[1], sid=sid, previous=first["x-response-id"]), answers[1])
        assert second["x-session-id"] == sid, second
        assert len(c.posts) == 2, c.posts

        c.w.stop()
        c.w.start()

        resumed = completed(c.send(prompts[2], sid=sid, previous=second["x-response-id"]), answers[2])
        assert resumed["x-session-id"] == sid, resumed
        assert resumed["x-session-number"] == first["x-session-number"], resumed
        assert len({headers["x-response-id"] for headers in (first, second, resumed)}) == 3
        assert len(c.posts) == 3, c.posts
        messages = c.posts[-1]["messages"]
        assert [(message["role"], message["content"]) for message in messages] == [
            ("system", "You are a helpful assistant."),
            ("user", prompts[0]),
            ("assistant", answers[0]),
            ("user", prompts[1]),
            ("assistant", answers[1]),
            ("user", prompts[2]),
        ], messages


if __name__ == "__main__":
    main()
