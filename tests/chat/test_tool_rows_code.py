#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_code.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import re
import sys
import tempfile
import time

from chat_session_fixture import OfflineChat
from cell_fixture import cell_receipt


PROMPT = "Run one small isolated JavaScript probe."
ANSWER = "The isolated probe finished with no live tools."
SOURCE_MARKER = "SRC_ONLY_7e3a"
OUTPUT_MARKER = "OUT_ONLY_9c2b"
PROBE = "undefined/undefined/undefined/undefined"
OUTPUT = f"{OUTPUT_MARKER} names=0 probe={PROBE}"
# The output marker is assembled at runtime so its full text is absent from the
# source. The cell also fails loudly if any host tool is reachable.
CODE = (
    f'const marker = "{SOURCE_MARKER}"; '
    'const names = Object.keys(tools); '
    'const probe = typeof globalThis.read_file + "/" + typeof globalThis.grep + "/" + '
    'typeof globalThis.glob + "/" + typeof globalThis.fetch; '
    f'if (marker.length === 0 || names.length !== 0 || probe !== "{PROBE}") '
    '{ throw new Error("LIVE_TOOLS_IN_CELL"); } '
    'return "OUT_" + "ONLY_9c2b names=" + names.length + " probe=" + probe;'
)
HINT = "(CTRL+e to expand)"
ROW = re.compile(r"^● ▸ spawn_script · [a-z0-9]+ · completed(?: · [0-9ms]+)?(?:\s+\(CTRL\+e to expand\))?$")


def squash(text):
    return re.sub(r"\s+", "", text)


def row_line(screen):
    rows = [line.strip() for line in screen.splitlines()
            if line.strip().startswith("● ▸ spawn_script")]
    assert len(rows) == 1, screen
    assert ROW.fullmatch(rows[0]), screen
    assert "◌ ▸ spawn_script" not in screen, screen
    return rows[0]


def wait_screen(tty, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        screen = tty.screen()
        if predicate(screen):
            return screen
        left = deadline - time.monotonic()
        if left <= 0 or tty.eof:
            raise AssertionError(screen[-1500:])
        tty.read(min(left, .04))


def assert_hidden(screen, *markers):
    flat = squash(screen)
    for marker in markers:
        assert marker not in flat, (marker, screen)


def check(binary):
    with tempfile.TemporaryDirectory(prefix="code-") as temp:
        with OfflineChat(binary, Path(temp).resolve(), rows=30, cols=120) as fixture:
            fixture.tool("spawn_script", {"code": CODE})
            fixture.reply(ANSWER)

            with fixture.launch("--tools", "spawn_script", "--no-search") as tty:
                tty.expect_idle()
                tty.send((PROMPT + "\r").encode())
                tty.expect_idle()
                assert len(fixture.requests) == 2, fixture.requests

                first, second = fixture.requests
                advertised = [tool["function"]["name"] for tool in first.get("tools", [])
                              if tool.get("type") == "function"]
                assert {"cancel_script", "spawn_script", "wait_script"} <= set(advertised), advertised
                assert [(m["role"], m.get("content")) for m in first["messages"]
                        if m["role"] != "system"] == [("user", PROMPT)], first
                assert SOURCE_MARKER not in json.dumps(first), first
                assert OUTPUT_MARKER not in json.dumps(first), first

                # The model-driven tool round ran once in a cell with no live
                # host tools; its raw source/result stayed on the wire.
                assert second["messages"][:-2] == first["messages"], second
                assistant, result = second["messages"][-2:]
                assert assistant["role"] == "assistant" and not assistant.get("content"), assistant
                call, = assistant["tool_calls"]
                assert call["id"] == result["tool_call_id"] == "call-0", (call, result)
                assert call["function"]["name"] == "spawn_script", call
                assert json.loads(call["function"]["arguments"]) == {"code": CODE}, call
                receipt = cell_receipt(result["content"])
                assert receipt["status"] == "completed" and not receipt.get("error"), receipt
                assert receipt["cell_id"], receipt
                assert receipt["output"].strip() == OUTPUT, receipt
                assert "LIVE_TOOLS_IN_CELL" not in result["content"], result

                # Collapsed transcript: one compact name row, source and raw
                # result hidden, chronological order, one expansion hint.
                screen = tty.screen()
                lines = screen.splitlines()
                row = row_line(screen)
                assert screen.count("spawn_script") == 1, screen
                assert screen.count(HINT) == 1, screen
                prompt_rows = [i for i, line in enumerate(lines) if PROMPT in line]
                answer_rows = [i for i, line in enumerate(lines) if ANSWER in line]
                row_rows = [i for i, line in enumerate(lines) if line.strip() == row]
                assert len(prompt_rows) == len(answer_rows) == len(row_rows) == 1, screen
                assert prompt_rows[0] < row_rows[0] < answer_rows[0], screen
                assert_hidden(screen, SOURCE_MARKER, OUTPUT_MARKER, "spawn_script|",
                              "constmarker", "LIVE_TOOLS_IN_CELL", "names=0")

                # Ctrl+E still reveals the existing detailed source/result trace.
                tty.send(b"\x05")
                tty.expect("Details on")
                expanded = wait_screen(
                    tty, lambda s: SOURCE_MARKER in squash(s) and OUTPUT_MARKER in squash(s))
                flat = squash(expanded)
                assert "spawn_script|Source:" in flat, expanded
                assert f"Receipt:{receipt['cell_id']}" in flat and "Output:" in flat, expanded
                assert ANSWER in expanded and PROMPT in expanded, expanded
                assert expanded.count(HINT) == 0, expanded
                row_line(expanded)
                assert len(fixture.requests) == 2, fixture.requests

                tty.send(b"\x05")
                tty.expect("Details off")
                collapsed = wait_screen(
                    tty, lambda s: SOURCE_MARKER not in squash(s) and OUTPUT_MARKER not in squash(s))
                assert_hidden(collapsed, SOURCE_MARKER, OUTPUT_MARKER, "spawn_script|")
                row_line(collapsed)
                assert collapsed.count(HINT) == 1, collapsed
                assert ANSWER in collapsed and PROMPT in collapsed, collapsed
                assert len(fixture.requests) == 2, fixture.requests

                # Inspector stays unchanged: compact preview hides trace details;
                # expanding it still shows the full Tool Trace.
                tty.send(b"\x0f")
                tty.expect("Inspector")
                compact = wait_screen(tty, lambda s: "Inspector" in s)
                assert_hidden(compact, SOURCE_MARKER, OUTPUT_MARKER)
                assert "Tool Trace" not in compact, compact

                tty.send(b"\x05G")
                panel = wait_screen(
                    tty,
                    lambda s: "Tool Trace" in s
                    and SOURCE_MARKER in squash(s) and OUTPUT_MARKER in squash(s),
                )
                assert "spawn_script" in panel and ANSWER in panel, panel
                assert len(fixture.requests) == 2, fixture.requests

                tty.send(b"q")
                tty.expect("Type a message")
                assert len(fixture.requests) == 2, fixture.requests
                tty.send(b"/quit\r")
            assert len(fixture.requests) == 2, fixture.requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: model spawn_script row hides source/result, details stay, and cells have no live tools")
