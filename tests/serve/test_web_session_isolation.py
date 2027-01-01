"""Verify that interleaved web sessions send isolated history to the provider."""

import sys

from web_chat_fixture import Chat


def main():
    with Chat(sys.argv[1]) as c:
        c.answers = ["cedar answer", "maple answer", "cedar follow-up answer"]

        status, first, body = c.send("cedar prompt")
        assert status == 200 and b"event: response.completed" in body, (status, body)
        first_sid = first["x-session-id"]
        first_response = first["x-response-id"]
        assert first_sid and first_response, first

        status, second, body = c.send("maple prompt")
        assert status == 200 and b"event: response.completed" in body, (status, body)
        second_sid = second["x-session-id"]
        assert second_sid and second_sid != first_sid, (first, second)

        status, resumed, body = c.send(
            "cedar follow-up", sid=first_sid, previous=first_response
        )
        assert status == 200 and b"event: response.completed" in body, (status, body)
        assert resumed["x-session-id"] == first_sid, resumed

        system = ("system", "You are a helpful assistant.")
        actual = [
            [(m["role"], m["content"]) for m in post["messages"]]
            for post in c.posts
        ]
        assert actual == [
            [system, ("user", "cedar prompt")],
            [system, ("user", "maple prompt")],
            [system, ("user", "cedar prompt"), ("assistant", "cedar answer"),
             ("user", "cedar follow-up")],
        ], actual


if __name__ == "__main__":
    main()
