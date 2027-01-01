#!/usr/bin/env python3
"""Plain prose mentioning fake tool syntax must not invent tool rows.

Run with python3 -B tests/chat/test_tool_rows_none.py /absolute/path/to/term-llm.
"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


PLAIN_PROMPT = "Mention read_file and grep in plain words only."
FAKE_ANSWER = (
    "Plain prose: read_file (fare.rb), grep (/fake/ in fake.rb) and "
    "edit_file were not called."
)
CONTROL_PROMPT = "Read fare.rb once."
CONTROL_ANSWER = "The real read control completed."
SOURCE = "fare.rb"
TOOL = "read_file"
RECEIPT = "NONE_CONTROL_RECEIPT_27"
ROW = f"● {TOOL} ({SOURCE})"
HINT = "(CTRL+e to expand)"


def dialogue(request):
    return [(message["role"], message.get("content")) for message in request["messages"]
            if message["role"] not in ("system", "developer")]


def has_calls(request):
    return any(message.get("tool_calls") or message.get("tool_call_id")
               for message in request["messages"])


def tool_names(request):
    return [entry["function"]["name"] for entry in request.get("tools", [])]


def assert_no_rows(screen):
    assert FAKE_ANSWER in screen, screen
    transcript = screen.rsplit("\n", 1)[0]
    # Within the transcript tool names occur only in the prompt and prose, never in invented rows.
    assert transcript.count("read_file") == 2, screen
    assert transcript.count("grep") == 2, screen
    assert transcript.count("edit_file") == 1, screen
    assert "●" not in screen and "○" not in screen, screen
    assert HINT not in screen, screen
    for suffix in ("· running", "· failed", "· denied", "· cancelled",
                   "· pending", "· queued"):
        assert suffix not in screen, (suffix, screen)


def check_disabled(binary, root):
    with OfflineChat(binary, root, rows=32, cols=160) as chat:
        chat.reply(FAKE_ANSWER)
        with chat.launch("--no-search", "--tools", "none") as tty:
            tty.expect_idle()
            tty.send((PLAIN_PROMPT + "\r").encode())
            initial = chat.wait_request(0)
            assert dialogue(initial) == [("user", PLAIN_PROMPT)], initial
            assert "tools" not in initial, initial
            assert not has_calls(initial), initial
            tty.expect(FAKE_ANSWER)
            tty.expect_idle()
            assert_no_rows(tty.screen())
            assert len(chat.requests) == 1, chat.requests
            tty.send(b"/quit\r")
        assert len(chat.requests) == 1, chat.requests


def check_enabled(binary, root):
    with OfflineChat(binary, root, rows=34, cols=160) as chat:
        fare = chat.cwd / SOURCE
        fare.write_text(RECEIPT + "\n", encoding="utf-8")
        chat.reply(FAKE_ANSWER)
        chat.tool(TOOL, {"path": SOURCE})
        chat.reply(CONTROL_ANSWER)

        with chat.launch("--no-search", "--tools", TOOL) as tty:
            tty.expect_idle()
            tty.send((PLAIN_PROMPT + "\r").encode())
            plain = chat.wait_request(0)
            assert dialogue(plain) == [("user", PLAIN_PROMPT)], plain
            assert sorted(tool_names(plain)) == ["manage_workspace", TOOL], plain
            assert not has_calls(plain), plain
            tty.expect(FAKE_ANSWER)
            tty.expect_idle()
            assert_no_rows(tty.screen())
            assert RECEIPT not in tty.screen(), tty.screen()
            assert len(chat.requests) == 1, chat.requests

            tty.send((CONTROL_PROMPT + "\r").encode())
            request = chat.wait_request(1)
            assert dialogue(request) == [
                ("user", PLAIN_PROMPT),
                ("assistant", FAKE_ANSWER),
                ("user", CONTROL_PROMPT),
            ], request
            assert sorted(tool_names(request)) == ["manage_workspace", TOOL], request
            assert not has_calls(request), request

            followup = chat.wait_request(2)
            assert followup["messages"][:-2] == request["messages"], followup
            assistant, result = followup["messages"][-2:]
            assert assistant["role"] == "assistant" and result["role"] == "tool", followup
            call, = assistant["tool_calls"]
            assert call["id"] == "call-1", call
            assert call["function"]["name"] == TOOL, call
            assert json.loads(call["function"]["arguments"]) == {"path": SOURCE}, call
            assert result["tool_call_id"] == call["id"], result
            assert RECEIPT in result["content"], result
            assert sum(len(m.get("tool_calls") or []) for m in followup["messages"]) == 1, followup
            assert sum(m["role"] == "tool" for m in followup["messages"]) == 1, followup

            tty.expect(CONTROL_ANSWER)
            tty.expect_idle()
            screen = tty.screen()
            assert screen.count("●") == 1 and "○" not in screen, screen
            assert screen.count(ROW) == 1, screen
            assert screen.count(HINT) == 1, screen
            assert FAKE_ANSWER in screen and CONTROL_PROMPT in screen, screen
            assert CONTROL_ANSWER in screen, screen
            assert RECEIPT not in screen and "read_file |" not in screen, screen
            order = [screen.index(marker) for marker in (
                PLAIN_PROMPT, FAKE_ANSWER, CONTROL_PROMPT, ROW, CONTROL_ANSWER)]
            assert order == sorted(order), screen
            assert len(chat.requests) == 3, chat.requests

            tty.send(b"\x05")  # Ctrl+E: existing details, never a new call.
            tty.expect("Details on")
            tty.expect(RECEIPT)
            expanded = tty.screen()
            assert ROW in expanded and CONTROL_ANSWER in expanded, expanded
            assert "read_file |" in expanded, expanded
            assert len(chat.requests) == 3, chat.requests

            tty.send(b"\x05")
            tty.expect("Details off")
            collapsed = tty.screen()
            assert ROW in collapsed and CONTROL_ANSWER in collapsed, collapsed
            assert RECEIPT not in collapsed and "read_file |" not in collapsed, collapsed
            assert len(chat.requests) == 3, chat.requests
            tty.send(b"/quit\r")

        assert len(chat.requests) == 3, chat.requests
        assert fare.read_text(encoding="utf-8") == RECEIPT + "\n"


def check(binary, root):
    check_disabled(binary, root / "disabled")
    check_enabled(binary, root / "enabled")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    with TemporaryDirectory(prefix="blood-none-") as temporary:
        check(sys.argv[1], Path(temporary).resolve())
    print("OK: plain prose fabricates no tool rows, while a real read renders one")
