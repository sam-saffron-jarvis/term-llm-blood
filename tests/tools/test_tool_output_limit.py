#!/usr/bin/env python3
"""Native tool results honor the configured Go engine text budget."""

from ask_driver import Ask, tool


SOURCE = "雪の日 " * 8 + "\n" + "the end 🌲🍎\n"


def read_output(limit):
    call = tool(id="read-notes", name="read_file", arguments='{"path":"notes.txt"}')
    with Ask(args=("--tools", "read_file", "--yolo"), turns=[[call], ["Read."]],
             files={"notes.txt": SOURCE}, gap=.01, start=.01,
             config_suffix=f"auto_compact: false\ntools:\n  max_tool_output_chars: {limit}\n") as fixture:
        assert fixture.finish(timeout=8) == 0, (fixture.stdout, fixture.stderr)
        assert len(fixture.requests) == 2, fixture.requests
        result = fixture.requests[1]["messages"][-1]
        assert result["role"] == "tool" and result["tool_call_id"] == "read-notes", result
        return result["content"]


def check():
    full = read_output(0)
    assert "雪の日" in full and "🌲🍎" in full and "truncated" not in full, full
    # Go core.TruncateToolResultText counts code points and the lines omitted,
    # keeping the slightly larger tail when the budget is odd.
    budget = 13
    head, tail = budget // 2, (budget + 1) // 2
    lines = 1 + full[head:-tail].count("\n")
    clipped = read_output(budget)
    assert clipped == (
        full[:head] + f"\n[...{len(full) - budget} chars truncated - {lines} lines...]\n"
        + full[-tail:]
    ), clipped


if __name__ == "__main__":
    check()
    print("OK: configurable rune budget clips native tool results")
