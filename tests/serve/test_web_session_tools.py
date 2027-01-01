#!/usr/bin/env python3
"""Run with python3 -B tests/serve/test_web_session_tools.py /absolute/path/to/term-llm."""

import sys

from web_chat_fixture import Chat, payload


def check(binary):
    with Chat(binary) as c:
        tool = {"type": "function", "name": "lookup", "parameters": {"type": "object"}}
        for tools in ([tool], []):
            request = payload("Do not dispatch this prompt")
            request.update(tools=tools, include_server_tools=True)
            status, _, body = c.post(request)
            assert 400 <= status < 500, (tools, status, body)
            assert not c.posts, c.posts

        request = payload("This is a text-only prompt")
        request["include_server_tools"] = True
        status, _, body = c.post(request)
        assert status == 200 and b"data: [DONE]" in body, (status, body)
        assert b"response.completed" in body, body
        (post,) = c.posts
        assert not {"tools", "tool_choice", "parallel_tool_calls", "include_server_tools"} & post.keys(), post


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native web chat rejects explicit tools before dispatch and forwards no tools")
