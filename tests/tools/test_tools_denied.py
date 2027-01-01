#!/usr/bin/env python3
"""Integrated regression for non-interactive ask tool denial:

    python3 -B tests/tools/test_tools_denied.py ./term-llm

With no TTY available, `ask --tools write_file,shell` must advertise and
request both approved tools, but a model-issued write_file and shell call must
be denied without performing either side effect. The denial errors must be
replayed to the model as tool results (matching ids), and the run must finish
without waiting for an approval prompt.

All state lives in the driver's temporary HOME/cwd; the only HTTP peer is the
driver's ephemeral 127.0.0.1 fixture. No real model/config is used.
"""

import json
import sys

from ask_driver import Ask


CALL_WRITE = "denied-write-1"
CALL_SHELL = "denied-shell-2"
WRITE_PATH = "write-side-effect.txt"
WRITE_CONTENT = "WRITE_SIDE_EFFECT_SENTINEL\n"
SHELL_MARKER = "shell-side-effect.txt"
SHELL_COMMAND = f"printf denied > {SHELL_MARKER}"
FINAL = "Final OK"
DENIAL_HINTS = (
    "deny", "denied", "approv", "permission", "not allowed", "disabled",
    "unavailable", "refus", "cancel", "requires",
)


def find_tool(request, name):
    entries = request.get("tools") or []
    assert isinstance(entries, list), entries
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") != "function":
            continue
        function = entry.get("function")
        if isinstance(function, dict) and function.get("name") == name:
            return function
    raise AssertionError((name, entries))


def check():
    write_args = {"path": WRITE_PATH, "content": WRITE_CONTENT}
    shell_args = {"command": SHELL_COMMAND}
    turns = [
        [
            {
                "choices": [{
                    "index": 0,
                    "delta": {"tool_calls": [{
                        "index": 0,
                        "id": CALL_WRITE,
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": json.dumps(write_args),
                        },
                    }]},
                    "finish_reason": None,
                }],
            },
            {
                "choices": [{
                    "index": 0,
                    "delta": {"tool_calls": [{
                        "index": 1,
                        "id": CALL_SHELL,
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": json.dumps(shell_args),
                        },
                    }]},
                    "finish_reason": None,
                }],
            },
        ],
        [FINAL],
    ]
    with Ask(
        args=("--approval", "prompt", "--tools", "write_file,shell", "--max-turns", "3"),
        turns=turns,
        tty=False,
        question="Try writing a file and running a shell command.",
    ) as s:
        code = s.finish(timeout=8)
        output = s.text
        stderr = s.stderr.decode("utf-8", errors="replace")

        # The process must terminate on its own in the pipe-based, no-TTY run.
        assert code == 0, (code, output[-900:], stderr[-900:])
        assert len(s.requests) == 2, (len(s.requests), s.requests, output[-900:])
        assert FINAL in output, (output[-900:], stderr[-900:])
        assert FINAL in s.stdout.decode("utf-8", errors="replace"), s.stdout[-900:]

        visible = output + "\n" + stderr
        for prompt in ("Allow write_file?", "Allow shell?", "y/n"):
            assert prompt not in visible, (prompt, visible[-900:])

        # Both explicitly selected tools are advertised in the first request.
        first, second = s.requests
        for name in ("write_file", "shell"):
            schema = find_tool(first, name)
            params = schema.get("parameters")
            assert isinstance(params, dict) and params.get("type") == "object", schema
            find_tool(second, name)

        # Denied calls must have no side effects in the temporary cwd/HOME.
        assert not (s.root / WRITE_PATH).exists(), "write_file side effect occurred"
        assert not (s.root / SHELL_MARKER).exists(), "shell side effect occurred"

        # Turn two replays the assistant calls and both error results with ids.
        messages = second.get("messages") or []
        assert [m.get("role") for m in messages] == ["system", "user", "assistant", "tool", "tool"], messages
        assistant, write_result, shell_result = messages[2:]
        calls = assistant.get("tool_calls") or []
        by_name = {call.get("function", {}).get("name"): call for call in calls}
        assert set(by_name) == {"write_file", "shell"}, calls
        assert by_name["write_file"]["id"] == CALL_WRITE, calls
        assert json.loads(by_name["write_file"]["function"]["arguments"]) == write_args, calls
        assert by_name["shell"]["id"] == CALL_SHELL, calls
        assert json.loads(by_name["shell"]["function"]["arguments"]) == shell_args, calls

        results = {write_result.get("tool_call_id"): write_result,
                   shell_result.get("tool_call_id"): shell_result}
        assert set(results) == {CALL_WRITE, CALL_SHELL}, (write_result, shell_result)
        for call_id in (CALL_WRITE, CALL_SHELL):
            content = results[call_id].get("content")
            assert isinstance(content, str) and content.strip(), results[call_id]
            lowered = content.lower()
            assert any(hint in lowered for hint in DENIAL_HINTS), (call_id, content)

        # Final state: still nothing executed, no lingering approval UI bytes.
        assert not (s.root / WRITE_PATH).exists(), "write_file executed after replay"
        assert not (s.root / SHELL_MARKER).exists(), "shell executed after replay"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    check()
    print("OK: non-tty ask denies write_file/shell without side effects and replays errors")
