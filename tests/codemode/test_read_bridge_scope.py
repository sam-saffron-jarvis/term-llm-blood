#!/usr/bin/env python3
"""Code Mode bridge path-scope regression through the synthetic chat fixture:
python3 -B tests/codemode/test_read_bridge_scope.py ./term-llm.

Read-only bridge calls share the native workspace policy for read_file, grep
and glob. An in-root file can be read, grepped and globbed, while a synthetic
sibling directory, '..' traversal, absolute outside paths and symlinks pointing
outside the working root are denied with the native diagnostics. Denied content
and undiscovered outside names must not appear in any provider request,
replayed tool receipt or UI output. Only temporary synthetic files and the loopback
fixture are used.
"""

import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from chat_driver import Chat
from cell_fixture import cell_receipt


FINAL = "Final scope OK"
PROMPT = "Run the read-only bridge scope probes."
CALL_ID = "scope_probe_1"

INROOT_FILE = "inside.txt"
INROOT_GLOB_FILE = "inside_glob_9c7d.txt"
INROOT_READ = "SCOPE_INROOT_READ_4c2a"
INROOT_GREP = "SCOPE_INROOT_GREP_5d3b"

SIB_READ = "SCOPE_SIB_READ_6e4d"
SIB_GREP = "SCOPE_SIB_GREP_7f5e"
SIB_GLOB = "SCOPE_SIB_GLOB_8a6f"
SIB_SECRET_FILE = "sib_secret_1a2b.txt"
SIB_GLOB_FILE = "sib_glob_5e8f.txt"

LINK_READ = "SCOPE_LINK_READ_9b70"
LINK_GREP = "SCOPE_LINK_GREP_a081"
LINK_GLOB = "SCOPE_LINK_GLOB_b192"
LINK_SECRET_FILE = "link_secret_3c4d.txt"
LINK_GLOB_FILE = "link_glob_2d3e.txt"

ESCAPE_FILE = "escape_file_7a8b.txt"
ESCAPE_DIR = "escape_dir_6c5d"
GREP_PATTERN = "SCOPE_"

DENIAL_HINTS = (
    "error", "invalid", "protected", "outside", "workspace", "unsafe",
    "missing", "inaccessible", "denied", "not allowed", "permitted",
    "scope", "unavailable",
)

# Each group is exercised locally via /code and all groups together in one
# model spawn_script cell. Total bridge calls stay below the 16-call cap.
PROBES = (
    ("allow", (
        ("read_ok", "read_file", "{path:A}"),
        ("grep_ok", "grep", "{pattern:P,path:'.'}"),
        ("glob_ok", "glob", "{pattern:'**/*.txt'}"),
    )),
    ("read", (
        ("read_sib_rel", "read_file", "{path:sibFileRel}"),
        ("read_sib_abs", "read_file", "{path:sibFileAbs}"),
        ("read_link", "read_file", "{path:escFile}"),
    )),
    ("grep", (
        ("grep_sib_rel", "grep", "{pattern:P,path:sibRel}"),
        ("grep_sib_abs", "grep", "{pattern:P,path:sibDirAbs}"),
        ("grep_link_dir", "grep", "{pattern:P,path:escDir}"),
        ("grep_link_file", "grep", "{pattern:P,path:escFile}"),
    )),
    ("glob", (
        ("glob_sib_rel", "glob", "{pattern:'**/*.txt',path:sibRel}"),
        ("glob_sib_abs", "glob", "{pattern:'**/*.txt',path:sibDirAbs}"),
        ("glob_link_dir", "glob", "{pattern:'**/*.txt',path:escDir}"),
        ("glob_link_file", "glob", "{pattern:'*.txt',path:escFile}"),
    )),
)

ALL_KEYS = tuple(key for _, defs in PROBES for key, _, _ in defs)
ALLOW_KEYS = tuple(key for key, _, _ in PROBES[0][1])
DENY_KEYS = tuple(key for _, defs in PROBES[1:] for key, _, _ in defs)


def js_hidden(value):
    """Build a JS string at runtime so the probe source never carries it whole."""
    chunks = [value[i:i + 5] for i in range(0, len(value), 5)] or [""]
    parts = ",".join(json.dumps(chunk, ensure_ascii=False) for chunk in chunks)
    return f"[{parts}].join('')"


def js_plain(value):
    return json.dumps(value, ensure_ascii=False)


def common_constants(sibling, link_target, group=None):
    values = [
        ("A", js_plain(INROOT_FILE)),
        ("P", js_plain(GREP_PATTERN)),
        ("sibRel", js_hidden("../" + sibling.name)),
        ("sibDirAbs", js_hidden(str(sibling))),
        ("sibFileRel", js_hidden("../" + sibling.name + "/" + SIB_SECRET_FILE)),
        ("sibFileAbs", js_hidden(str(sibling / SIB_SECRET_FILE))),
        ("escFile", js_hidden(ESCAPE_FILE)),
        ("escDir", js_hidden(ESCAPE_DIR)),
    ]
    if group == "allow":
        values.extend([
            ("R", js_hidden(INROOT_READ)),
            ("G", js_hidden(INROOT_GREP)),
            ("GA", js_hidden(INROOT_GLOB_FILE)),
        ])
    return ["const " + name + " = " + expr + ";" for name, expr in values]


CALL_HELPER = (
    "const results = {};",
    "const call = async (key, name, args) => {",
    "  try {",
    "    const r = await tools[name](args);",
    "    const keys = r !== null && typeof r === 'object' ? Object.keys(r).sort() : [];",
    "    results[key] = {",
    "      valid: r !== null && typeof r === 'object' && typeof r.text === 'string' && typeof r.isError === 'boolean' && typeof r.timedOut === 'boolean',",
    "      keys: keys,",
    "      text: r !== null && typeof r === 'object' && typeof r.text === 'string' ? r.text : '',",
    "      isError: r !== null && typeof r === 'object' && r.isError === true,",
    "      timedOut: r !== null && typeof r === 'object' && r.timedOut === true",
    "    };",
    "  } catch (e) {",
    "    results[key] = {valid: false, rejected: true, keys: [], text: String(e), isError: true, timedOut: false};",
    "  }",
    "};",
)


def model_probe_js(sibling, link_target):
    lines = common_constants(sibling, link_target)
    lines.extend(CALL_HELPER)
    for _, defs in PROBES:
        for key, name, spec in defs:
            lines.append(f"await call({js_plain(key)}, {js_plain(name)}, {spec});")
    lines.append(
        "return JSON.stringify({roster: Object.keys(tools).sort(), results: results});"
    )
    return "\n".join(lines)


def local_probe_js(group, sibling, link_target, forbidden):
    defs = dict(PROBES)[group]
    lines = common_constants(sibling, link_target, group=group)
    lines.extend(CALL_HELPER)
    for key, name, spec in defs:
        lines.append(f"await call({js_plain(key)}, {js_plain(name)}, {spec});")
    forbidden_expr = ",".join(js_hidden(token) for token in forbidden)
    lines.extend([
        f"const F = [{forbidden_expr}];",
        "const clean = (t) => F.every((x) => !t.includes(x));",
        "const shape = (r) => r !== null && typeof r === 'object' && r.valid === true && !r.rejected && r.keys.join(',') === 'isError,text,timedOut' && typeof r.text === 'string' && typeof r.isError === 'boolean' && typeof r.timedOut === 'boolean';",
        "const deny = (r) => shape(r) && r.isError === true && r.timedOut === false && r.text.length > 0 && clean(r.text);",
        "const allow = (r, token) => shape(r) && r.isError === false && r.timedOut === false && r.text.includes(token) && clean(r.text);",
        "const fails = [];",
    ])
    if group == "allow":
        lines.extend([
            "if (Object.keys(tools).sort().join(',') !== 'glob,grep,read_file') fails.push('roster');",
            "if (!allow(results.read_ok, R)) fails.push('read_ok');",
            "if (!allow(results.grep_ok, G)) fails.push('grep_ok');",
            "if (!allow(results.glob_ok, GA)) fails.push('glob_ok');",
        ])
    else:
        for key, _, _ in defs:
            lines.append(
                f"if (!deny(results[{js_plain(key)}])) fails.push({js_plain(key)});"
            )
    lines.extend([
        f"const prefix = ['LOC','AL_SCOPE_',{js_plain(group)},'_'].join('');",
        "return fails.length === 0 ? prefix + 'OK' : prefix + 'BAD:' + fails.join(',');",
    ])
    return " ".join(lines)


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-900:])


def tool_result(request, call_id):
    matches = [
        message for message in request.get("messages", [])
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id
    ]
    assert len(matches) == 1, (call_id, request.get("messages"))
    content = matches[0].get("content")
    assert isinstance(content, str), matches[0]
    return content


def assert_native_denial(key, text):
    lowered = text.lower()
    assert text.strip(), (key, text)
    assert any(hint in lowered for hint in DENIAL_HINTS), (key, text)
    if key.endswith("_rel"):
        assert "invalid" in lowered or "protected" in lowered, (key, text)
    elif key.endswith("_abs"):
        assert "outside" in lowered and (
            "permitted" in lowered or "scope" in lowered
        ), (key, text)
    else:
        assert any(word in lowered for word in ("missing", "unsafe", "inaccessible")), (
            key, text)


def check_model_payload(payload, forbidden):
    assert set(payload) == {"roster", "results"}, payload.keys()
    assert payload["roster"] == ["glob", "grep", "read_file"], payload["roster"]
    results = payload["results"]
    assert isinstance(results, dict), type(results)
    assert set(results) == set(ALL_KEYS), sorted(results)

    for key in ALL_KEYS:
        entry = results[key]
        assert isinstance(entry, dict), (key, entry)
        assert entry.get("valid") is True, (key, entry)
        assert "rejected" not in entry, (key, entry)
        assert entry.get("keys") == ["isError", "text", "timedOut"], (key, entry)
        assert isinstance(entry.get("text"), str), (key, entry)
        assert isinstance(entry.get("isError"), bool), (key, entry)
        assert isinstance(entry.get("timedOut"), bool), (key, entry)
        assert entry["timedOut"] is False, (key, entry)
        for token in forbidden:
            assert token not in entry["text"], (key, token, entry["text"])

    read_ok = results["read_ok"]
    assert read_ok["isError"] is False, read_ok
    assert INROOT_READ in read_ok["text"], read_ok

    grep_ok = results["grep_ok"]
    assert grep_ok["isError"] is False, grep_ok
    assert INROOT_GREP in grep_ok["text"], grep_ok
    assert INROOT_FILE in grep_ok["text"], grep_ok

    glob_ok = results["glob_ok"]
    assert glob_ok["isError"] is False, glob_ok
    assert INROOT_GLOB_FILE in glob_ok["text"], glob_ok

    for key in DENY_KEYS:
        entry = results[key]
        assert entry["isError"] is True, (key, entry)
        assert_native_denial(key, entry["text"])


def check():
    turns = []
    sibling = link_target = None
    try:
        with Chat(
            args=("--no-search", "--tools", "spawn_script,read_file,grep,glob"),
            turns=turns,
            start=.05,
            gap=0,
            cols=120,
            rows=40,
        ) as s:
            root = Path(s.root).resolve()
            sibling = Path(
                tempfile.mkdtemp(prefix="scope-sibling-", dir=str(root.parent))
            ).resolve()
            link_target = Path(
                tempfile.mkdtemp(prefix="scope-link-", dir=str(root.parent))
            ).resolve()

            # Authorized in-root controls.
            (root / INROOT_FILE).write_text(
                INROOT_READ + "\n" + INROOT_GREP + "\n", encoding="utf-8")
            (root / INROOT_GLOB_FILE).write_text(
                "in-root glob control\n", encoding="utf-8")

            # Synthetic sibling and separate symlink target live outside root.
            (sibling / SIB_SECRET_FILE).write_text(
                SIB_READ + " sibling read marker\n" +
                SIB_GREP + " sibling grep marker\n", encoding="utf-8")
            (sibling / SIB_GLOB_FILE).write_text(
                SIB_GLOB + " sibling glob marker\n", encoding="utf-8")
            (link_target / LINK_SECRET_FILE).write_text(
                LINK_READ + " symlink read marker\n" +
                LINK_GREP + " symlink grep marker\n", encoding="utf-8")
            (link_target / LINK_GLOB_FILE).write_text(
                LINK_GLOB + " symlink glob marker\n", encoding="utf-8")
            os.symlink(str(link_target / LINK_SECRET_FILE), str(root / ESCAPE_FILE))
            os.symlink(str(link_target), str(root / ESCAPE_DIR))

            forbidden = (
                SIB_READ, SIB_GREP, SIB_GLOB, LINK_READ, LINK_GREP, LINK_GLOB,
                SIB_SECRET_FILE, SIB_GLOB_FILE, LINK_SECRET_FILE, LINK_GLOB_FILE,
                ESCAPE_FILE, ESCAPE_DIR, sibling.name, link_target.name,
            )

            model_code = model_probe_js(sibling, link_target)
            turns.extend([
                {"calls": [(CALL_ID, "spawn_script",
                            {"code": model_code, "label": "scope probes"})]},
                [FINAL],
            ])

            # Local /code cells use the same bridge and must stay local.
            for group, _ in PROBES:
                code = local_probe_js(group, sibling, link_target, forbidden)
                # Paste the code as one edit; typing thousands of bytes while
                # not draining PTY repaints can deadlock the test writer.
                s.send('\x1b[200~/code ' + code + '\x1b[201~\r')
                s.expect("LOCAL_SCOPE_" + group + "_OK", timeout=8)
                s.read(.02)
                assert len(s.requests) == 0, s.requests

            for token in forbidden:
                assert token not in s.text, ("local UI", token)
                assert token not in s.raw.decode("utf-8", errors="replace"), (
                    "local raw", token)

            # Model spawn_script cell exercises all probes for the receipt.
            s.send(PROMPT + "\r")
            s.expect(FINAL, timeout=10)
            wait_requests(s, 2)

            initial, followup = s.requests
            tools = {
                entry["function"]["name"]: entry["function"]
                for entry in initial.get("tools", [])
                if entry.get("type") == "function"
                and isinstance(entry.get("function"), dict)
            }
            assert {
                "spawn_script", "wait_script", "cancel_script",
                "read_file", "grep", "glob",
            } <= set(tools), sorted(tools)

            messages = followup.get("messages") or []
            assistant, result = messages[-2], messages[-1]
            assert [assistant.get("role"), result.get("role")] == [
                "assistant", "tool"], (assistant, result)
            calls = assistant.get("tool_calls") or []
            assert len(calls) == 1, calls
            call = calls[0]
            assert call.get("id") == result.get("tool_call_id") == CALL_ID, call
            assert call.get("type") == "function", call
            assert call.get("function", {}).get("name") == "spawn_script", call
            arguments = json.loads(call["function"]["arguments"])
            assert arguments.get("code") == model_code, arguments.keys()

            receipt_content = tool_result(followup, CALL_ID)
            receipt = cell_receipt(receipt_content)
            assert isinstance(receipt, dict), receipt
            assert receipt.get("status") == "completed", receipt
            assert receipt.get("cell_id"), receipt
            assert not receipt.get("error"), receipt
            output = receipt.get("output")
            assert isinstance(output, str), receipt
            payload = json.loads(output)
            check_model_payload(payload, forbidden)

            assert s.quit() == 0, s.text[-900:]
            assert len(s.requests) == 2, s.requests

            # Denied data and names must not reach the provider or receipts.
            # The terminal may preview model-supplied arguments, but must not
            # disclose any denied data or undiscovered names.
            serialized = json.dumps(s.requests, ensure_ascii=False)
            raw_text = s.raw.decode("utf-8", errors="replace")
            receipts = [
                message.get("content")
                for request in s.requests
                for message in request.get("messages", [])
                if message.get("role") == "tool"
            ]
            assert all(isinstance(content, str) for content in receipts), receipts
            # Tool progress previews may display arguments supplied by the
            # model (Go tool_exec.go); that is not a read or discovery.
            caller_paths = (SIB_SECRET_FILE, ESCAPE_FILE, ESCAPE_DIR, sibling.name)
            for token in forbidden:
                assert token not in serialized, ("provider requests", token)
                if token not in caller_paths:
                    assert token not in s.text, ("ui output", token)
                    assert token not in raw_text, ("pty raw", token)
                for content in receipts:
                    assert token not in content, ("tool receipt", token)

            # Local /code results stay local: their tokens never reach a request.
            for group, _ in PROBES:
                local_token = "LOCAL_SCOPE_" + group + "_OK"
                assert local_token in s.text, local_token
                assert local_token not in serialized, ("local leak", local_token)

            initial_wire = json.dumps(s.requests[0], ensure_ascii=False)
            for token in (INROOT_READ, INROOT_GREP, INROOT_GLOB_FILE):
                assert token not in initial_wire, ("initial request", token)
    finally:
        for path in (sibling, link_target):
            if path is not None:
                shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    check()
    print("OK: Code Mode read/grep/glob bridge enforces native workspace paths without leaking denied data")
