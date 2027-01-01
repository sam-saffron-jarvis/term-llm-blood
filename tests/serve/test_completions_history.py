"""Blood A49: stateless non-stream Chat Completions preserve text history."""

import json
from pathlib import Path
import sys

from completions_fixture import Scenario


ROUTE = "/audit/v1/chat/completions"
MODEL = "tiny"
HISTORY = [
    {"role": "system", "content": '  Use «literal» <tags> & "quotes".\n'},
    {"role": "user", "content": '雪 ☃\tpath\\to\\notes\r\n'},
    {"role": "assistant", "content": 'I said "sí" and left a trailing space '},
    {"role": "user", "content": '  Recheck 🪴; keep the literal sequence \\n.  '},
]
FRESH = [{"role": "user", "content": "Independent request: árbol."}]
FIRST_REPLY = ('  Réponse "雪"', '\nnext\\line 🪴  ')
SECOND_REPLY = ("New ", "résumé.")
USAGE = {"prompt_tokens": 37, "completion_tokens": 6, "total_tokens": 43}
UPSTREAM_ID = "fixture-upstream-id"


def respond(handler, request):
    measured = request["messages"][-1] == HISTORY[-1]
    reply = FIRST_REPLY if measured else SECOND_REPLY

    def chunk(choices, **extra):
        return {
            "id": UPSTREAM_ID,
            "object": "chat.completion.chunk",
            "created": 1,
            "model": MODEL,
            "choices": choices,
            **extra,
        }

    frames = [
        chunk([{"index": 0, "delta": {"role": "assistant", "content": reply[0]},
                "finish_reason": None}]),
        chunk([{"index": 0, "delta": {"content": reply[1]}, "finish_reason": None}]),
        chunk([{"index": 0, "delta": {}, "finish_reason": "stop"}]),
    ]
    if measured:
        frames.append(chunk([], usage=USAGE))
    body = (
        "".join(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n" for frame in frames)
        + "data: [DONE]\n\n"
    ).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
    handler.wfile.flush()


def completion(fixture, request, expected_reply):
    status, headers, body = fixture.request("POST", ROUTE, request)
    assert status == 200, (status, body)
    assert headers["content-type"].split(";", 1)[0] == "application/json", headers
    result = json.loads(body)
    assert result["object"] == "chat.completion", result
    assert result["model"] == MODEL, result
    assert isinstance(result["id"], str) and result["id"] not in ("", UPSTREAM_ID), result
    assert type(result["created"]) is int and result["created"] > 0, result
    choices = result["choices"]
    assert isinstance(choices, list) and len(choices) == 1, result
    choice = choices[0]
    assert type(choice["index"]) is int and choice["index"] == 0, choice
    assert choice["finish_reason"] == "stop", choice
    message = choice["message"]
    assert message["role"] == "assistant", message
    assert message["content"] == "".join(expected_reply), message
    assert not message.get("tool_calls"), message
    return result


def main(binary):
    with Scenario(binary, respond=respond) as fixture:
        first = completion(
            fixture, {"model": f"  {MODEL}  ", "stream": False, "messages": HISTORY}, FIRST_REPLY
        )
        assert first["usage"] == USAGE, first
        assert len(fixture.posts) == 1, fixture.posts

        # Neither a model override nor any previous transcript is supplied.
        second = completion(fixture, {"messages": FRESH}, SECOND_REPLY)
        assert "usage" not in second, second
        assert second["id"] != first["id"], (first, second)
        assert len(fixture.posts) == 2, fixture.posts
        for post, messages in zip(fixture.posts, (HISTORY, FRESH)):
            assert post["model"] == MODEL and post["stream"] is True, post
            assert post["messages"] == messages, post
            assert not {"tools", "tool_choice", "parallel_tool_calls"}.intersection(post), post

        status, _, body = fixture.request(
            "POST", ROUTE, {"model": "not-the-startup-model", "messages": FRESH}
        )
        assert status == 400, (status, body)
        assert len(fixture.posts) == 2, fixture.posts


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/blood-cli")
    main(sys.argv[1])
