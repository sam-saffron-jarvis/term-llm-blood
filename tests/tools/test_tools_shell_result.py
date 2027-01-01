#!/usr/bin/env python3
"""Shell capture parity with Go's formatShellResult and process exit conventions."""

import json

from ask_driver import Ask, tool


def run_shell(args):
    turns = [[tool(id="shell-1", name="shell", arguments=json.dumps(args))], ["Done."]]
    # Go engine/request.go applies a second, global 20k limit to the shell
    # receipt. Disable it to test the separate capture limit in tools/shell.go.
    with Ask(args=("--tools", "shell", "--yolo"), turns=turns, start=0, gap=0,
             config_suffix="auto_compact: false\ntools:\n  max_tool_output_chars: 0\n") as ask:
        code = ask.finish(timeout=8)
        assert code == 0 and "Done." in ask.text, (code, ask.text, ask.stderr)
        assert len(ask.requests) == 2, ask.requests
        return ask.requests[1]["messages"][-1]["content"]


def check():
    assert run_shell({"command": "printf out; printf err >&2; exit 124"}) == (
        "stdout:\nout\n\nstderr:\nerr\n\nexit_code: 124"
    )
    assert run_shell({"command": "kill -TERM $$"}) == "\nexit_code: -1"
    assert run_shell({"command": "printf before; sleep 5 & wait", "timeout_seconds": 1}) == (
        "[Command timed out]\n\nstdout:\nbefore\n"
    )
    # Exceed the limit by one byte to distinguish a full buffer from truncation.
    exact = run_shell({"command": "printf '%051200d' 0"})
    assert exact == "stdout:\n" + "0" * 51200 + "\n\nexit_code: 0", len(exact)
    over = run_shell({"command": "printf '%051201d' 0 >&2"})
    assert over == ("stderr:\n" + "0" * 51200 + "\n\nexit_code: 0"
                    "\n\n[Output truncated due to size limit]"), len(over)


if __name__ == "__main__":
    check()
    print("OK: shell deadline, exit status, and per-stream truncation")
