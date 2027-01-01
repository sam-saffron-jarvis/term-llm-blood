#!/usr/bin/env python3
"""Bridge acceptance through a PTY chat and loopback model server:
python3 -B tests/codemode/test_read_bridge_bridge.py ./term-llm.

A model-issued spawn_script cell discovers only the three explicitly selected
native read-only tools, describes their schemas, and composes bounded read_file,
glob, and grep calls against synthetic cwd files. The follow-up request replays
the stable call id and completed cell receipt; intermediate file data read but
not emitted by the cell must not reach the provider.
"""

import json
import time

from chat_driver import Chat
from cell_fixture import cell_receipt


CALL_ID = "bridge_spawn_1"
PROMPT = "Inspect the selected read-only tools from inside one JavaScript cell."
FINAL = "BridgeCompleted"

READ_FILE = "range-source.txt"
READ_HEADER = "OUT_OF_RANGE_HEADER_7A3E"
READ_ONE = "READ_RANGE_LINE_ONE_B91C"
READ_TWO = "READ_RANGE_LINE_TWO_C42D"
READ_TAIL = "OUT_OF_RANGE_TAIL_5E80"
READ_BODY = "\n".join((READ_HEADER, READ_ONE, READ_TWO, READ_TAIL)) + "\n"

HIDDEN_FILE = "intermediate-cache.txt"
HIDDEN_TOKEN = "HIDDEN_INTERMEDIATE_DATA_4F2A"
HIDDEN_SECOND = "HIDDEN_SECOND_LINE_6C11"
HIDDEN_BODY = f"{HIDDEN_TOKEN} must remain inside the cell\n{HIDDEN_SECOND}\n"

GLOB_ALPHA = "glob-picked-alpha.txt"
GLOB_BETA = "glob-picked-beta.txt"
GLOB_DECOY = "glob-decoy.md"

GREP_FILE = "grep-source.txt"
GREP_MATCH = "GREP_BRIDGE_RESULT_8D17"
GREP_BEFORE = "grep context before 2A09"
GREP_AFTER = "grep context after 9B44"
GREP_BODY = "\n".join((GREP_BEFORE, f"{GREP_MATCH} first matched body", GREP_AFTER)) + "\n"

CODE = """const names = Object.keys(tools);
const all = await describeTools(names);
const picked = await describeTools(["read_file", "grep", "glob"]);
const read = await tools.read_file({path: "range-source.txt", start_line: 2, end_line: 3});
const globbed = await tools.glob({pattern: "*.txt"});
const grepped = await tools.grep({pattern: "GREP_BRIDGE_RESULT", include: "*.txt", context_lines: 0, max_results: 5});
const hidden = await tools.read_file({path: "intermediate-cache.txt"});
function summary(list) {
  return list.map((item) => ({
    name: item.name,
    keys: Object.keys(item).sort(),
    described: typeof item.description === "string" && item.description.length > 0,
    schemaType: item.inputSchema && item.inputSchema.type,
    required: item.inputSchema && item.inputSchema.required,
    properties: item.inputSchema && item.inputSchema.properties
      ? Object.keys(item.inputSchema.properties).sort() : []
  }));
}
return JSON.stringify({
  names: names,
  all: summary(all),
  picked: picked.map((item) => item.name),
  read: {text: read.text, isError: read.isError, timedOut: read.timedOut},
  glob: {text: globbed.text, isError: globbed.isError, timedOut: globbed.timedOut},
  grep: {text: grepped.text, isError: grepped.isError, timedOut: grepped.timedOut},
  hidden: {length: hidden.text.length, isError: hidden.isError, timedOut: hidden.timedOut}
});"""


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def check_call(call, result):
    assert call["id"] == result["tool_call_id"] == CALL_ID, (call, result)
    assert call["type"] == "function", call
    assert call["function"]["name"] == "spawn_script", call
    assert json.loads(call["function"]["arguments"]) == {"code": CODE}, call


def check_schema_summary(payload):
    expected = ["glob", "grep", "read_file"]
    assert sorted(payload["names"]) == expected, payload["names"]
    assert payload["picked"] == ["read_file", "grep", "glob"], payload["picked"]

    described = {entry["name"]: entry for entry in payload["all"]}
    assert set(described) == set(expected), payload["all"]
    requirements = {
        "read_file": (["path"], {"path", "start_line", "end_line"}),
        "glob": (["pattern"], {"pattern", "path"}),
        "grep": (["pattern"], {"pattern", "path", "include", "exclude",
                               "context_lines", "max_results",
                               "files_with_matches", "multiline", "type"}),
    }
    for name, (required, properties) in requirements.items():
        entry = described[name]
        assert entry["keys"] == ["description", "inputSchema", "name", "outputSchema",
                                  "returns", "schema_hash"], (name, entry)
        assert entry["described"] is True, (name, entry)
        assert entry["schemaType"] == "object", (name, entry)
        assert entry["required"] == required, (name, entry)
        assert properties <= set(entry["properties"]), (name, entry)


def check_tool_results(payload):
    for tool in ("read", "glob", "grep", "hidden"):
        assert payload[tool]["isError"] is False, (tool, payload[tool])
        assert payload[tool]["timedOut"] is False, (tool, payload[tool])

    read_text = payload["read"]["text"]
    assert "2: " + READ_ONE in read_text, read_text
    assert "3: " + READ_TWO in read_text, read_text
    for omitted in (READ_HEADER, READ_TAIL):
        assert omitted not in read_text, (omitted, read_text)

    glob_text = payload["glob"]["text"]
    for expected in (GLOB_ALPHA, GLOB_BETA):
        assert expected in glob_text, (expected, glob_text)
    assert GLOB_DECOY not in glob_text, glob_text

    grep_text = payload["grep"]["text"]
    assert GREP_FILE in grep_text, grep_text
    assert GREP_MATCH in grep_text, grep_text
    # Go's grep.go defaults context_lines <= 0 to two context lines.
    assert GREP_BEFORE in grep_text and GREP_AFTER in grep_text, grep_text

    # The full hidden file was returned to JavaScript but only its length was
    # emitted; a zero/error read would not prove the intermediate path ran.
    assert payload["hidden"]["length"] > len(HIDDEN_TOKEN), payload["hidden"]


def check():
    turns = [
        {"calls": [(CALL_ID, "spawn_script", {"code": CODE})]},
        [FINAL],
    ]
    with Chat(
        args=("--tools", "spawn_script,read_file,glob,grep", "--no-search", "--yolo"),
        turns=turns,
        start=.08,
        gap=.05,
        cols=100,
        rows=30,
    ) as s:
        root = s.root
        (root / READ_FILE).write_text(READ_BODY, encoding="utf-8")
        (root / HIDDEN_FILE).write_text(HIDDEN_BODY, encoding="utf-8")
        (root / GLOB_ALPHA).write_text("alpha fixture\n", encoding="utf-8")
        (root / GLOB_BETA).write_text("beta fixture\n", encoding="utf-8")
        (root / GLOB_DECOY).write_text("decoy fixture\n", encoding="utf-8")
        (root / GREP_FILE).write_text(GREP_BODY, encoding="utf-8")

        s.send(PROMPT + "\r")
        s.expect(FINAL, timeout=10)
        wait_requests(s, 2)
        initial, followup = s.requests

        # Bridge calls stay inside the cell: only the model's spawn_script call
        # and its receipt are appended to the provider transcript.
        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        check_call(calls[0], result)
        assert "Allow spawn_script?" not in s.text, s.text[-900:]

        assert result.get("tool_call_id") == CALL_ID, result
        receipt = cell_receipt(result["content"])
        assert isinstance(receipt, dict), receipt
        assert receipt.get("status") == "completed", receipt
        assert not receipt.get("error"), receipt
        assert isinstance(receipt.get("cell_id"), str) and receipt["cell_id"], receipt
        output = receipt.get("output")
        assert isinstance(output, str), receipt
        payload = json.loads(output)
        check_schema_summary(payload)
        check_tool_results(payload)

        # Un-emitted intermediate file data and out-of-range read data must not
        # reach any provider request, including the final follow-up.
        wire = "\n".join(
            json.dumps(request, ensure_ascii=False, sort_keys=True)
            for request in s.requests
        )
        for secret in (HIDDEN_TOKEN, HIDDEN_SECOND, READ_HEADER, READ_TAIL):
            assert secret not in CODE
            assert secret not in wire, (secret, wire[-900:])
            assert secret not in output, (secret, output)

        # The single user prompt is not duplicated by the bridge round.
        assert [m for m in messages if m.get("role") == "user"] == [
            {"role": "user", "content": PROMPT}
        ], messages
        assert len(s.requests) == 2, s.requests
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: PTY loopback spawn discovers schemas and composes bounded read, glob, and grep without leaking intermediate data")
