#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_pair.py /absolute/path/to/term-llm."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


PROMPT = "Inspect the Ruby fare implementation."
ANSWER = "The fare is defined in Ruby."
FOLLOWUP = "What did you inspect?"
FOLLOWUP_ANSWER = "I inspected the fare implementation."
FILE = "fare.rb"
MATCH = "def fare # MATCH_CANARY"
OTHER = "end # READ_ONLY_CANARY"
READ_ARGS = {"path": FILE}
GREP_ARGS = {"pattern": "fare", "path": FILE, "context_lines": 0}
HINT = "(CTRL+e to expand)"
READ_ROW = "● read_file (fare.rb)"
GREP_ROW = "● grep (/fare/ in fare.rb)"


def check_screen(tty, *, followup=False):
    screen = tty.screen()
    footer = screen.splitlines()[-1]
    assert footer == "fixture:latest · tools:read_file,grep", screen
    markers = [PROMPT, "read_file", "grep", ANSWER, FOLLOWUP, FOLLOWUP_ANSWER]
    actual = [line.strip() for line in screen.splitlines()[:-1]
              if any(marker in line for marker in markers)]
    expected = [f"❯ {PROMPT}", f"{READ_ROW} {HINT}", GREP_ROW, ANSWER]
    if followup:
        expected.extend([f"❯ {FOLLOWUP}", FOLLOWUP_ANSWER])
    assert actual == expected, screen
    assert screen.count(HINT) == 1, screen
    for hidden in ("MATCH_CANARY", "READ_ONLY_CANARY", "○ read_file", "○ grep",
                   '"pattern"', '"path"'):
        assert hidden not in screen, (hidden, screen)


def check_tool_round(before, after, *, index, name, args):
    messages = after["messages"]
    assert messages[:-2] == before["messages"], messages
    assistant, result = messages[-2:]
    assert assistant["role"] == "assistant", assistant
    assert not assistant.get("content"), assistant
    call, = assistant["tool_calls"]
    assert call["id"] == f"call-{index}", call
    assert call["type"] == "function", call
    assert call["function"]["name"] == name, call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert result["role"] == "tool" and result["tool_call_id"] == call["id"], result
    return result["content"]


def check(binary):
    with TemporaryDirectory(prefix="pair-") as temp:
        with OfflineChat(binary, Path(temp).resolve(), rows=30, cols=120) as chat:
            fare = chat.cwd / FILE
            contents = f"{MATCH}\n{OTHER}"
            fare.write_text(contents, encoding="utf-8")
            chat.tool("read_file", READ_ARGS)
            chat.tool("grep", GREP_ARGS)
            chat.reply(ANSWER)
            chat.reply(FOLLOWUP_ANSWER)

            with chat.launch("--no-search", "--tools", "read_file,grep") as tty:
                tty.expect_idle()
                tty.send(f"{PROMPT}\r".encode())
                tty.expect_idle()
                check_screen(tty)

                first, second, third = chat.requests
                user = {"role": "user", "content": PROMPT}
                assert [m for m in first["messages"] if m["role"] != "system"] == [user], first
                advertised = {t["function"]["name"] for t in first["tools"]
                              if t["type"] == "function"}
                assert {"read_file", "grep"} <= advertised, first
                read = check_tool_round(first, second, index=0, name="read_file", args=READ_ARGS)
                assert read == f"1: {MATCH}\n2: {OTHER}", read
                grep = check_tool_round(second, third, index=1, name="grep", args=GREP_ARGS)
                # Go treats zero as auto/default context, not as a request to suppress it.
                assert FILE in grep and grep.count(MATCH) == 1 and OTHER in grep, grep

                tty.send(f"{FOLLOWUP}\r".encode())
                tty.expect_idle()
                check_screen(tty, followup=True)
                assert len(chat.requests) == 4, chat.requests
                assert chat.requests[-1]["messages"] == third["messages"] + [
                    {"role": "assistant", "content": ANSWER},
                    {"role": "user", "content": FOLLOWUP},
                ], chat.requests[-1]
                assert fare.read_text(encoding="utf-8") == contents
                tty.send(b"/quit\r")
            assert len(chat.requests) == 4, chat.requests


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    if not args.binary.is_absolute():
        parser.error("binary must be an absolute path")
    check(args.binary)
    print("OK: two tool rounds stay inline once each and replay only on the wire")
