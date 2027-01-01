#!/usr/bin/env python3
"""Ask non-TTY auto-read regression: python3 -B tests/tools/test_tools_ask.py ./term-llm.

The model is offered read_file, glob, and grep via a single --tools list. In a
non-TTY run those read-only tools must execute without any approval prompt,
their real sandbox results must be committed to the next request, and the
third request must be reached to produce the final answer.
"""

import json

from ask_driver import Ask, tool


FINAL = "Final OK"


def tool_messages(request):
    return {
        message.get("tool_call_id"): message
        for message in request.get("messages", [])
        if message.get("role") == "tool"
    }


def assistant_calls(request):
    calls = {}
    for message in request.get("messages", []):
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls[call.get("id")] = (call.get("type"), function.get("name"),
                                     json.loads(function.get("arguments", "{}")))
    return calls


def check_schemas(request):
    tools = [
        entry.get("function", {})
        for entry in request.get("tools", [])
        if entry.get("type") == "function"
    ]
    names = [entry.get("name") for entry in tools]
    # Pinned Go includes its permission-gated workspace tool with local reads.
    assert len(names) == 4 and set(names) == {"read_file", "glob", "grep", "manage_workspace"}, names
    by_name = {entry["name"]: entry for entry in tools}
    assert by_name["read_file"]["parameters"].get("required") == ["path"], by_name
    assert by_name["glob"]["parameters"].get("required") == ["pattern"], by_name
    assert by_name["grep"]["parameters"].get("required") == ["pattern"], by_name


def check():
    files = {
        "sample.txt": "alpha needle one\nbeta plain\n",
        "notes/other.txt": "gamma needle two\n",
        "skip.log": "hidden-trap-marker\n",
    }
    turns = [
        [tool(id="r1", name="read_file", arguments=json.dumps({"path": "sample.txt"}))],
        [
            tool(id="g1", name="glob", arguments=json.dumps({"pattern": "**/*.txt"}), index=0),
            tool(id="q1", name="grep", arguments=json.dumps({"pattern": "needle"}), index=1),
        ],
        [FINAL],
    ]
    with Ask(
        args=("--porcelain", "--tools", "read_file,glob,grep"),
        question="Use the file tools and report what you find.",
        files=files,
        turns=turns,
        start=.07,
        gap=.05,
    ) as s:
        code = s.finish(timeout=8)
        combined = s.stdout + s.stderr
        assert code == 0, (code, s.stdout, s.stderr, s.text[-900:])
        assert len(s.requests) == 3, len(s.requests)
        # Tools are auto-read: no approval prompt or confirmation was required.
        assert b"Allow " not in combined and b"y/n" not in combined, combined
        assert b"approval" not in combined.lower(), combined
        assert s.stderr == b"", s.stderr
        # --porcelain suppresses Go's completed tool rows but keeps the final spacer.
        assert s.stdout == f"{FINAL}\n\n".encode(), s.stdout

        first, second, third = s.requests
        for request in (first, second, third):
            check_schemas(request)
            assert request.get("stream") is True, request

        # Turn two: the actual numbered read_file content is in the history
        # alongside the original user prompt and assistant tool call.
        assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "tool"], second["messages"]
        read_calls = assistant_calls(second)
        assert read_calls.get("r1") == ("function", "read_file", {"path": "sample.txt"}), read_calls
        read_result = tool_messages(second).get("r1")
        assert read_result is not None, second["messages"]
        assert "1: alpha needle one" in read_result["content"], read_result["content"]
        assert "2: beta plain" in read_result["content"], read_result["content"]

        # Turn three: history accumulates both turns' actual results. glob
        # lists matching txt files only; grep reports real matching lines.
        third_calls = assistant_calls(third)
        assert third_calls.get("r1") == ("function", "read_file", {"path": "sample.txt"}), third_calls
        assert third_calls.get("g1") == ("function", "glob", {"pattern": "**/*.txt"}), third_calls
        assert third_calls.get("q1") == ("function", "grep", {"pattern": "needle"}), third_calls
        results = tool_messages(third)
        assert set(results) == {"r1", "g1", "q1"}, sorted(results)
        assert "alpha needle one" in results["r1"]["content"], results["r1"]

        glob_text = results["g1"]["content"]
        assert "sample.txt" in glob_text and "other.txt" in glob_text, glob_text
        assert "skip.log" not in glob_text and "hidden-trap-marker" not in glob_text, glob_text

        grep_text = results["q1"]["content"]
        assert "sample.txt" in grep_text and "alpha needle one" in grep_text, grep_text
        assert "other.txt" in grep_text and "gamma needle two" in grep_text, grep_text
        assert "hidden-trap-marker" not in grep_text and "skip.log" not in grep_text, grep_text


if __name__ == "__main__":
    check()
    print("OK: ask non-TTY auto-read tools return actual results and reach third turn")
