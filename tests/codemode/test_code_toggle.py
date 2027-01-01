#!/usr/bin/env python3
"""Run with python3 -B tests/codemode/test_code_toggle.py ./term-llm.

/code on and /code off toggle model tool exposure locally; tools must never
appear on the wire unless explicitly opted in via --tools or /code on.
"""

from chat_driver import Chat


def tool_names(request):
    names = []
    for tool in request.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        name = function.get("name") if isinstance(function, dict) else tool.get("name")
        if name:
            names.append(name)
    return names


def assert_no_tools(request):
    assert "tools" not in request, request
    assert not tool_names(request), request


def assert_spawn_script(request):
    assert "spawn_script" in tool_names(request), request


def check_toggle_from_default():
    with Chat(args=("--no-search",), turns=[["default reply"], ["on reply"], ["off reply"]], gap=0) as s:
        s.send("default turn\r")
        s.expect("default reply")
        assert len(s.requests) == 1, s.requests
        assert_no_tools(s.requests[-1])
        s.read(.1)

        # /code on is local: it must not itself produce a model request.
        s.send("/code on\r")
        s.read(.15)
        assert len(s.requests) == 1, s.requests

        s.send("opted in turn\r")
        s.expect("on reply")
        assert len(s.requests) == 2, s.requests
        assert_spawn_script(s.requests[-1])
        s.read(.1)

        # /code off is local too and removes tools from later requests.
        s.send("/code off\r")
        s.read(.15)
        assert len(s.requests) == 2, s.requests

        s.send("opted out turn\r")
        s.expect("off reply")
        assert len(s.requests) == 3, s.requests
        assert_no_tools(s.requests[-1])
        s.read(.1)

        s.send("/quit\r")
        assert s.finish(timeout=5) == 0, s.text
        assert len(s.requests) == 3, s.requests


def check_flag_opt_in_and_off():
    with Chat(args=("--tools", "spawn_script", "--no-search"),
              turns=[["flag reply"], ["off reply"]], gap=0) as s:
        s.send("flag turn\r")
        s.expect("flag reply")
        assert len(s.requests) == 1, s.requests
        assert_spawn_script(s.requests[-1])
        s.read(.1)

        s.send("/code off\r")
        s.read(.15)
        assert len(s.requests) == 1, s.requests

        s.send("disabled turn\r")
        s.expect("off reply")
        assert len(s.requests) == 2, s.requests
        assert_no_tools(s.requests[-1])
        s.read(.1)

        s.send("/quit\r")
        assert s.finish(timeout=5) == 0, s.text
        assert len(s.requests) == 2, s.requests


if __name__ == "__main__":
    check_toggle_from_default()
    check_flag_opt_in_and_off()
    print("OK: /code on/off toggles model tools only on explicit opt-in")
