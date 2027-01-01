#!/usr/bin/env python3
"""Denied Code Mode bridge probes in a real loopback chat PTY.

Run with: python3 -B tests/codemode/test_read_bridge_denied.py ./term-llm

Only spawn_script, read_file, and the unrelated native write_file tool are
selected. The model starts one authorized cell that must see exactly the
read_file bridge entry, reject denied grep/write_file calls and denied
describeTools requests, and still complete a positive read_file call. Denied
probe content must never reach the receipt, provider requests, or terminal.
"""

import json
import time

from chat_driver import Chat
from cell_fixture import cell_receipt


CALL_ID = "denied-bridge"
PROMPT = "Probe the selected code tool bridge."
FINAL = "DeniedProbeComplete"
ALLOWED_FILE = "allowed-bridge.txt"
OTHER_FILE = "other-bridge.txt"
WRITE_TARGET = "bridge-denied-write.txt"
ALLOWED_CONTENT = "AUTH_" + "READ_" + "MARKER_07"
DENIED_GREP_CONTENT = "FORBIDDEN_" + "GREP_" + "CONTENT_07"
DENIED_WRITE_CONTENT = "FORBIDDEN_" + "WRITE_" + "CONTENT_07"
SUCCESS_OUTPUT = "DENIED_OK roster=read_file read=" + ALLOWED_CONTENT

# All marker strings used by denied probes are assembled at runtime so the
# echoed cell source and JSON tool arguments never contain the full canary.
CODE = """
function fail(tag, detail) {
  throw new Error("DENIED_" + tag + (detail ? ":" + detail : ""));
}
function errDetail(error) {
  var code = "";
  var message = "";
  try {
    if (error && typeof error.code === "string") code = error.code;
  } catch (_) {}
  try {
    if (error && typeof error.message === "string") message = error.message;
    else message = String(error);
  } catch (_) {}
  return code + "|" + message;
}
async function expectDenied(run, tag, forbidden) {
  var detail = null;
  try {
    await run();
  } catch (error) {
    detail = errDetail(error);
  }
  if (detail === null) fail(tag + "_ALLOWED");
  if (detail.indexOf("unknown_tool") < 0 && detail.indexOf("permission_denied") < 0)
    fail(tag + "_NOT_UNKNOWN", detail.slice(0, 160));
  for (var i = 0; i < forbidden.length; i++) {
    if (forbidden[i] && detail.indexOf(forbidden[i]) >= 0)
      fail(tag + "_ECHOED_INPUT");
  }
}

var roster = Object.keys(tools);
if (roster.length !== 1 || roster[0] !== "read_file")
  fail("ROSTER", roster.join(","));
if (Object.getPrototypeOf(tools) !== null) fail("PROTOTYPE");
if (!Object.isFrozen(tools)) fail("NOT_FROZEN");
if (!Object.prototype.hasOwnProperty.call(tools, "read_file"))
  fail("NO_READ_FILE");
if (typeof tools.read_file !== "function") fail("READ_FILE_NOT_FUNCTION");
if (("grep" in tools) || ("glob" in tools) || ("write_file" in tools) ||
    ("shell" in tools)) fail("PHANTOM_ENTRY");

var listed = await describeTools(roster);
if (!Array.isArray(listed) || listed.length !== 1) fail("LIST_COUNT");
var meta = listed[0];
var metaKeys = Object.keys(meta).sort().join(",");
if (metaKeys !== "description,inputSchema,name,outputSchema,returns,schema_hash") fail("LIST_KEYS", metaKeys);
if (meta.name !== "read_file") fail("LIST_NAME", String(meta.name));
if (typeof meta.description !== "string" || !meta.description)
  fail("LIST_DESCRIPTION");
if (!meta.inputSchema || typeof meta.inputSchema !== "object")
  fail("SCHEMA");
if (meta.inputSchema.type !== "object")
  fail("SCHEMA_TYPE", String(meta.inputSchema.type));
var props = meta.inputSchema.properties;
if (!props || !props.path || props.path.type !== "string")
  fail("SCHEMA_PATH");

var emptyList = await describeTools([]);
if (!Array.isArray(emptyList) || emptyList.length !== 0) fail("EMPTY_LIST");
var one = await describeTools(["read_file"]);
if (!Array.isArray(one) || one.length !== 1 || one[0].name !== "read_file")
  fail("REQUESTED_LIST");

await expectDenied(function () {
  return describeTools(["grep"]);
}, "DESCRIBE_GREP", []);
await expectDenied(function () {
  return describeTools(["write_file"]);
}, "DESCRIBE_WRITE_FILE", []);
await expectDenied(function () {
  return describeTools(["read_file", "grep"]);
}, "DESCRIBE_MIXED", []);

var deniedNeedle = "FORBIDDEN_" + "GREP_" + "CONTENT_07";
await expectDenied(function () {
  return tools.grep({pattern: deniedNeedle, path: "other-bridge.txt"});
}, "CALL_GREP", [deniedNeedle]);

var deniedWrite = "FORBIDDEN_" + "WRITE_" + "CONTENT_07";
await expectDenied(function () {
  return tools.write_file({path: "bridge-denied-write.txt", content: deniedWrite});
}, "CALL_WRITE_FILE", [deniedWrite]);

var authorized = "AUTH_" + "READ_" + "MARKER_07";
var read = await tools.read_file({path: "allowed-bridge.txt"});
if (!read || typeof read !== "object") fail("READ_RESULT");
var readKeys = Object.keys(read).sort().join(",");
if (readKeys !== "isError,text,timedOut") fail("READ_KEYS", readKeys);
if (read.isError !== false) fail("READ_ERROR", String(read.isError));
if (read.timedOut !== false) fail("READ_TIMEOUT", String(read.timedOut));
if (typeof read.text !== "string") fail("READ_TEXT");
if (read.text.indexOf(authorized) < 0) fail("READ_CONTENT");

return "DENIED_OK roster=" + roster.join(",") + " read=" + authorized;
"""


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function"
    }


def wait_requests(session, count, timeout=10):
    deadline = time.monotonic() + timeout
    while len(session.requests) < count and time.monotonic() < deadline:
        session.read(.025)
    assert len(session.requests) == count, (
        count,
        len(session.requests),
        session.requests,
        session.text[-900:],
    )
    return session.requests[count - 1]


def check():
    turns = [
        {"calls": [(CALL_ID, "spawn_script", {"code": CODE})]},
        [FINAL],
    ]
    with Chat(
        args=("--tools", "spawn_script,read_file", "--no-search", "--yolo"),
        turns=turns,
        gap=0,
    ) as session:
        (session.root / ALLOWED_FILE).write_text(
            ALLOWED_CONTENT + "\n", encoding="utf-8"
        )
        (session.root / OTHER_FILE).write_text(
            DENIED_GREP_CONTENT + "\n", encoding="utf-8"
        )

        session.send(PROMPT + "\r")
        initial = wait_requests(session, 1)
        offered = function_tools(initial)
        for expected in ("spawn_script", "read_file"):
            assert expected in offered, (expected, sorted(offered))
        assert not {"grep", "glob", "write_file"} & offered.keys(), sorted(offered)

        followup = wait_requests(session, 2)
        assert followup["messages"][:-2] == initial["messages"], followup
        assistant, result = followup["messages"][-2:]
        assert assistant["role"] == "assistant", assistant
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call["id"] == CALL_ID, call
        assert call["type"] == "function", call
        assert call["function"]["name"] == "spawn_script", call
        assert json.loads(call["function"]["arguments"]) == {"code": CODE}, call
        assert result["role"] == "tool", result
        assert result["tool_call_id"] == CALL_ID, result

        receipt = cell_receipt(result["content"])
        assert receipt["status"] == "completed", receipt
        assert not receipt.get("error"), receipt
        assert receipt["cell_id"], receipt
        assert receipt["output"] == SUCCESS_OUTPUT, receipt

        session.expect(FINAL, timeout=10)
        assert session.quit() == 0, session.text[-900:]

        # Denied probes never return their synthetic file bytes to the model,
        # receipt, or local terminal, and the denied write did not happen.
        wire = json.dumps(session.requests, ensure_ascii=False)
        rendered = session.text
        for denied in (DENIED_GREP_CONTENT, DENIED_WRITE_CONTENT):
            assert denied not in wire, (denied, session.requests)
            assert denied not in rendered, (denied, rendered[-900:])
        assert not (session.root / WRITE_TARGET).exists()
        assert len(session.requests) == 2, session.requests


if __name__ == "__main__":
    check()
    print(
        "OK: denied Code Mode roster excludes grep/write_file; denied calls and "
        "describes fail without content while authorized read_file succeeds"
    )
