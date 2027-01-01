#!/usr/bin/env python3
"""Chat context occupancy reflects the last request, not summed billing."""

from ask_driver import tool
from chat_driver import Chat


def usage(prompt, output):
    return {"choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": output,
                                     "total_tokens": prompt + output}}


def check():
    call = tool(id="read-one", name="read_file", arguments='{"path":"note.txt"}')
    # Ask Go's context tracker to display the latest prompt and output, even
    # though two sets of prompt tokens count toward the billing summary.
    with Chat(args=("--tools", "read_file", "--yolo"),
              config_suffix="    context_window: 200000\n    max_output_tokens: 10000\n"
                            "auto_compact: false\ntools:\n  max_tool_output_chars: 13\n",
              turns=[[call, usage(30000, 17)], ["Done reading.", usage(41000, 9)]],
              files={"note.txt": "Beginning " + "x" * 40 + " end"}, cols=128) as fixture:
        fixture.send(b"Read the note.\r")
        fixture.expect("Done reading.", timeout=6)
        fixture.expect("~41K/190K", timeout=6)
        assert len(fixture.requests) == 2, fixture.requests
        result = fixture.requests[1]["messages"][-1]
        assert result["role"] == "tool" and result["tool_call_id"] == "read-one", result
        assert result["content"] == "1: Beg\n[...44 chars truncated - 1 lines...]\nxxx end", result


def check_initial_estimate():
    # 1981 bytes are 496 estimated tokens. The previous four-token framing
    # surcharge rounded the footer up to 1K before seeing any provider usage.
    with Chat(args=("--tools", "none"),
              config_suffix="    context_window: 200000\n    max_output_tokens: 10000\n"
                            "chat:\n  instructions: " + "x" * 1981 + "\n",
              cols=128) as fixture:
        fixture.expect("~0K/190K", timeout=6)
        assert not fixture.requests


if __name__ == "__main__":
    check()
    check_initial_estimate()
    print("OK: chat footer reports last provider request occupancy")
