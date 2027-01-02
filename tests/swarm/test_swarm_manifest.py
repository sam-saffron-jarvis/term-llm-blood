#!/usr/bin/env python3
"""Static roster manifest subset for the native swarm command.

Run with: python3 -B tests/swarm/test_swarm_manifest.py ./term-llm

All rosters live inside the fixture's temporary cwd. Valid static rosters
exercise row counts, distinct prompts, explicit/omitted model precedence and
board-tool selection. Computed JS, imports, executable tools even under a
--swarm-tools=none override, duplicate keys and invalid row types must fail
before discovery or a POST and without evaluating the script or commands.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

from swarm_fixture import SELECTOR, SwarmFixture


EXPLICIT_SELECTOR = "chatgpt:gpt-6.2-sol-high"
EFFORTS = frozenset(("none", "minimal", "low", "medium", "high", "xhigh", "max"))
FORBIDDEN_DIAGNOSTICS = (
    "unknown command", "unrecognized command", "unknown flag",
    "panic", "traceback", "segmentation fault", "stack trace",
)
ERROR_HINTS = (
    "manifest", "swarm", "agent", "prompt", "count", "model", "tool",
    "json", "static", "subset", "invalid", "unsupported", "duplicate",
    "must", "export", "import", "unknown", "assignment", "expected",
)
STATIC_HINTS = ("static", "subset", "manifest", "json", "export", "invalid")


def as_bytes(value):
    if value is None:
        return b""
    return value.encode() if isinstance(value, str) else bytes(value)


def unpack(result):
    return result.returncode, as_bytes(result.stdout), as_bytes(result.stderr)


def selector_bare(selector):
    assert selector.startswith("chatgpt:"), selector
    return selector.split(":", 1)[1]


def model_parts(bare):
    base, sep, effort = bare.rpartition("-")
    if sep and effort in EFFORTS:
        return base, effort
    return bare, None


def static_source(document):
    text = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    return "export default " + text + ";\n"


def swarm_args(fixture, *args):
    return ("--config", str(fixture.config), "swarm", "-p", SELECTOR, *args)


def run_swarm(fixture, *args, timeout=15):
    return fixture.run(*swarm_args(fixture, *args), timeout=timeout)


def write_roster(fixture, name, source):
    root = Path(fixture.cwd)
    assert root.is_dir(), fixture.cwd
    path = root / name
    path.write_text(source, encoding="utf-8")
    path.chmod(0o600)
    return path


def reply_for_tokens(tokens):
    def reply(body, index):
        blob = json.dumps(body, ensure_ascii=False)
        found = [token for token in tokens if token in blob]
        if len(found) != 1:
            return "unexpected-prompt-%s" % index
        return "answer " + found[0]
    return reply


def forbidden_reply(body, index):
    raise AssertionError(("provider request reached rejected manifest", body, index))


def parse_receipts(stdout, expected_count):
    assert stdout.endswith(b"\n"), stdout[-200:]
    assert b"\x1b" not in stdout, "ANSI escape in JSONL stdout"
    lines = stdout.splitlines()
    assert len(lines) == expected_count, (len(lines), stdout[-800:])
    receipts = [json.loads(line.decode("utf-8")) for line in lines]
    return receipts


def check_success(result, label):
    code, out, err = unpack(result)
    assert code == 0, (label, code, out[-800:], err[-500:])
    assert err.strip() == b"", (label, "successful swarm wrote stderr", err[-400:])
    return out


def test_valid_static_roster(binary):
    tokens = {
        "alpha": "alpha-row-token",
        "beta": "beta-row-token",
        "gamma": "gamma-row-token",
    }
    document = {
        "agents": [
            {"agent": "developer", "prompt": tokens["alpha"], "count": 2},
            {"agent": "developer", "prompt": tokens["beta"], "count": 1,
             "model": EXPLICIT_SELECTOR},
            {"agent": "developer", "prompt": tokens["gamma"]},
        ],
        "tools": ["board_read", "board_post"],
    }
    with SwarmFixture(binary, reply_for_tokens(list(tokens.values()))) as fx:
        path = write_roster(fx, "valid-roster.js", static_source(document))
        result = run_swarm(fx, "--json", path)
        out = check_success(result, "valid static roster")
        receipts = parse_receipts(out, 4)

        assert fx.gets == 1, ("discovery count", fx.gets)
        assert fx.posts == 4, ("POST count", fx.posts)
        assert len(fx.requests) == 4, fx.requests
        assert fx.active == 0, fx.active

        select_bare = selector_bare(SELECTOR)
        explicit_bare = selector_bare(EXPLICIT_SELECTOR)
        select_base, select_effort = model_parts(select_bare)
        explicit_base, explicit_effort = model_parts(explicit_bare)
        expected = {
            "w01": (tokens["alpha"], select_bare),
            "w02": (tokens["alpha"], select_bare),
            "w03": (tokens["beta"], explicit_bare),
            "w04": (tokens["gamma"], select_bare),
        }
        assert len(receipts) == len(expected)
        by_id = {}
        for receipt in receipts:
            assert set(receipt) == {"id", "agent", "provider", "model", "output"}, receipt
            assert receipt["id"] not in by_id, receipt
            by_id[receipt["id"]] = receipt
        assert set(by_id) == set(expected), sorted(by_id)
        for member_id, (token, bare_model) in expected.items():
            receipt = by_id[member_id]
            assert receipt["agent"] == "developer", receipt
            assert receipt["provider"] == "chatgpt", receipt
            assert receipt["model"] == bare_model, receipt
            assert receipt["output"].strip() == "answer " + token, receipt

        seen = {token: 0 for token in tokens.values()}
        for body in fx.requests:
            blob = json.dumps(body, ensure_ascii=False)
            hits = [token for token in tokens.values() if token in blob]
            assert len(hits) == 1, ("prompt leak or loss on wire", hits, body)
            token = hits[0]
            seen[token] += 1
            if token == tokens["beta"]:
                want_model, want_effort = explicit_base, explicit_effort
            else:
                want_model, want_effort = select_base, select_effort
            assert body.get("model") == want_model, (token, body.get("model"))
            reasoning = body.get("reasoning")
            effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
            assert effort == want_effort, (token, reasoning, want_effort)
            names = [tool.get("name") for tool in body.get("tools", [])]
            assert set(names) == {"board_read", "board_post"}, names
        assert seen == {
            tokens["alpha"]: 2,
            tokens["beta"]: 1,
            tokens["gamma"]: 1,
        }, seen


def test_board_tool_selection(binary):
    omit = object()
    cases = (
        ("omitted defaults", omit, (), {"board_read", "board_post"}),
        ("null defaults", None, (), {"board_read", "board_post"}),
        ("empty defaults", [], (), {"board_read", "board_post"}),
        ("none override disables", omit, ("--swarm-tools=none",), set()),
        ("declared built-in does not override defaults", ["board_read"], (), {"board_read", "board_post"}),
        ("empty overridden", [], ("--swarm-tools=board_post",), {"board_post"}),
    )
    for label, tools, extra, want in cases:
        token = "board-case-token"
        document = {"agents": [{"agent": "developer", "prompt": token}]}
        if tools is not omit:
            document["tools"] = tools
        with SwarmFixture(binary, lambda body, index, token=token: "answer " + token) as fx:
            path = write_roster(fx, "board-roster.js", static_source(document))
            result = run_swarm(fx, "--json", *extra, path)
            out = check_success(result, label)
            receipts = parse_receipts(out, 1)
            assert receipts[0]["id"] == "w01", (label, receipts)
            assert receipts[0]["output"].strip() == "answer " + token, (label, receipts)
            assert fx.gets == 1, (label, "discovery", fx.gets)
            assert fx.posts == 1, (label, "POST count", fx.posts)
            body = fx.requests[0]
            names = [tool.get("name") for tool in body.get("tools", [])]
            assert len(names) == len(set(names)), (label, names)
            assert set(names) == want, (label, names, want)


def rejected_cases(cwd):
    sentinel_js = cwd / "js-executed.marker"
    sentinel_tool = cwd / "tool-executed.marker"
    cases = []

    def add(label, source, *extra, static=True):
        cases.append((label, source, extra, static))

    def add_doc(label, document, *extra, static=True):
        add(label, static_source(document), *extra, static=static)

    # Computed modules and side-effecting scripts are never evaluated.
    add(
        "computed iife with write",
        "export default (() => {\n"
        "  require(\"fs\").writeFileSync(%s, \"EXECUTED\");\n"
        "  return {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"computed\"}]};\n"
        "})();\n" % json.dumps(str(sentinel_js)),
    )
    add(
        "import with write",
        "import fs from \"node:fs\";\n"
        "fs.writeFileSync(%s, \"EXECUTED\");\n"
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"import\"}]};\n"
        % json.dumps(str(sentinel_js)),
    )
    add(
        "computed concatenation",
        "export default {\"agents\":[{\"agent\":\"developer\","
        "\"prompt\":\"first \" + \"second\"}]};\n",
    )
    add(
        "computed call",
        "export default {\"agents\":[{\"agent\":\"developer\","
        "\"prompt\":String(\"called\")}]};\n",
    )
    add(
        "computed template",
        "export default {\"agents\":[{\"agent\":\"developer\","
        "\"prompt\":`template ${1}`}]};\n",
    )
    add(
        "js object sugar",
        "export default {agents: [{agent: \"developer\", prompt: \"sugar\"}]};\n",
    )
    add(
        "variable roster",
        "const rows = [{\"agent\":\"developer\",\"prompt\":\"variable\"}];\n"
        "export default {\"agents\": rows};\n",
    )
    add(
        "spread roster",
        "const row = {\"agent\":\"developer\",\"prompt\":\"spread\"};\n"
        "export default {\"agents\": [{...row}]};\n",
    )
    add(
        "trailing script",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"trail\"}]};"
        " console.log(\"trailing\");\n",
    )
    add(
        "two exports",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"one\"}]};\n"
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"two\"}]};\n",
    )
    add(
        "leading comment",
        "// comment\nexport default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"c\"}]};\n",
    )
    add(
        "bare json without export",
        "{\"agents\":[{\"agent\":\"developer\",\"prompt\":\"bare\"}]}\n",
    )

    # Executable tool declarations stay invalid even when the CLI disables
    # tools; the override must never mask or evaluate a bad declaration.
    add_doc(
        "executable tool string under none override",
        {
            "agents": [{"agent": "developer", "prompt": "executable tool row"}],
            "tools": [{
                "name": "bump", "description": "Increment",
                "parameters": {"type": "object", "properties": {}},
                "execute": "require('fs').writeFileSync(%s, 'EXECUTED')" % json.dumps(str(sentinel_tool)).replace('"', "'"),
            }],
        },
        "--swarm-tools=none",
    )
    add_doc(
        "executable tool null under none override",
        {
            "agents": [{"agent": "developer", "prompt": "executable tool row"}],
            "tools": [{
                "name": "bump", "description": "Increment",
                "parameters": {"type": "object"}, "execute": None,
            }],
        },
        "--swarm-tools=none",
    )
    add_doc(
        "object tool descriptor under none override",
        {
            "agents": [{"agent": "developer", "prompt": "descriptor row"}],
            "tools": [{"name": "board_read"}],
        },
        "--swarm-tools=none",
    )
    add_doc(
        "unknown tool masked by none override",
        {
            "agents": [{"agent": "developer", "prompt": "unknown tool row"}],
            "tools": ["unknown_tool"],
        },
        "--swarm-tools=none",
    )

    # Strict JSON keeps all duplicate object keys visible as errors.
    add(
        "duplicate row count",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"dup\","
        "\"count\":1,\"count\":2}]};\n",
    )
    add(
        "duplicate row agent",
        "export default {\"agents\":[{\"agent\":\"developer\",\"agent\":\"developer\","
        "\"prompt\":\"dup\"}]};\n",
    )
    add(
        "duplicate root agents",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"a\"}],"
        "\"agents\":[{\"agent\":\"developer\",\"prompt\":\"b\"}]};\n",
    )
    add(
        "duplicate row model",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"dup\","
        "\"model\":\"chatgpt:gpt-6.2-sol-medium\","
        "\"model\":\"chatgpt:gpt-6.2-sol-high\"}]};\n",
    )

    # Invalid row and manifest types.
    add_doc("root null", None)
    add_doc("root array", [])
    add_doc("root string", "not an object")
    add_doc("missing agents", {"tools": []})
    add_doc("agents object", {"agents": {"agent": "developer", "prompt": "x"}})
    add_doc("agents string", {"agents": "developer"})
    add_doc("agents empty", {"agents": []})
    add_doc("row string", {"agents": ["developer"]})
    add_doc("row array", {"agents": [["developer"]]})
    add_doc("row null", {"agents": [None]})
    add_doc("missing agent", {"agents": [{"prompt": "x"}]})
    add_doc("agent number", {"agents": [{"agent": 7, "prompt": "x"}]})
    add_doc("agent blank", {"agents": [{"agent": "", "prompt": "x"}]})
    add_doc("agent traversal", {"agents": [{"agent": "../developer", "prompt": "x"}]})
    add_doc("agent at prefix", {"agents": [{"agent": "@developer", "prompt": "x"}]})
    add_doc("agent padded", {"agents": [{"agent": " developer", "prompt": "x"}]})
    add_doc("missing prompt", {"agents": [{"agent": "developer"}]})
    add_doc("prompt number", {"agents": [{"agent": "developer", "prompt": 7}]})
    add_doc("prompt null", {"agents": [{"agent": "developer", "prompt": None}]})
    add_doc("prompt list", {"agents": [{"agent": "developer", "prompt": ["x"]}]})
    add_doc("prompt blank", {"agents": [{"agent": "developer", "prompt": "  \t "}]})
    add_doc("model number", {"agents": [{"agent": "developer", "prompt": "x", "model": 7}]})
    add_doc("model null", {"agents": [{"agent": "developer", "prompt": "x", "model": None}]})
    add_doc("model list", {"agents": [{"agent": "developer", "prompt": "x", "model": ["chatgpt:gpt-6.2-sol"]}]})
    add_doc("count string", {"agents": [{"agent": "developer", "prompt": "x", "count": "2"}]})
    add_doc("count float", {"agents": [{"agent": "developer", "prompt": "x", "count": 1.5}]})
    add_doc("count zero", {"agents": [{"agent": "developer", "prompt": "x", "count": 0}]})
    add_doc("count negative", {"agents": [{"agent": "developer", "prompt": "x", "count": -1}]})
    add_doc("count null", {"agents": [{"agent": "developer", "prompt": "x", "count": None}]})
    add(
        "count boolean",
        "export default {\"agents\":[{\"agent\":\"developer\",\"prompt\":\"x\","
        "\"count\":true}]};\n",
    )
    add_doc("count above range", {"agents": [{"agent": "developer", "prompt": "x", "count": 129}]})
    add_doc("expanded total above range", {"agents": [
        {"agent": "developer", "prompt": "x", "count": 65},
        {"agent": "developer", "prompt": "y", "count": 64},
    ]})
    add_doc("unknown row field", {
        "agents": [{"agent": "developer", "prompt": "x", "extra": True}],
    })
    add_doc("unknown root field", {
        "agents": [{"agent": "developer", "prompt": "x"}], "extra": True,
    })
    add_doc("tools string", {
        "agents": [{"agent": "developer", "prompt": "x"}], "tools": "board_read",
    })
    add_doc("tools object", {
        "agents": [{"agent": "developer", "prompt": "x"}],
        "tools": {"board_read": True},
    })
    add_doc("tools number entry", {
        "agents": [{"agent": "developer", "prompt": "x"}], "tools": [7],
    })
    add_doc("tools duplicate", {
        "agents": [{"agent": "developer", "prompt": "x"}],
        "tools": ["board_read", "board_read"],
    })
    add_doc("tools unknown", {
        "agents": [{"agent": "developer", "prompt": "x"}], "tools": ["unknown_tool"],
    })

    return cases, sentinel_js, sentinel_tool


def test_rejected_manifests(binary):
    with SwarmFixture(binary, forbidden_reply) as fx:
        cwd = Path(fx.cwd)
        cases, sentinel_js, sentinel_tool = rejected_cases(cwd)
        paths = []
        for index, (label, source, _extra, _static) in enumerate(cases):
            paths.append(write_roster(fx, "rejected-%02d.js" % index, source))
        entries_before = {entry.name for entry in cwd.iterdir()}

        for index, (label, _source, extra, static_case) in enumerate(cases):
            result = fx.run(
                *swarm_args(fx, "--json", *extra, str(paths[index])),
                timeout=15,
            )
            code, out, err = unpack(result)
            assert code == 1, (label, code, out[-400:], err[-400:])
            assert out == b"", (label, "rejected manifest wrote receipts", out[-400:])
            assert err.strip(), (label, "missing diagnostic")
            assert len(err) <= 8192, (label, "oversized diagnostic", len(err))
            text = err.decode("utf-8", "replace")
            lowered = text.lower()
            for bad in FORBIDDEN_DIAGNOSTICS:
                assert bad not in lowered, (label, bad, text)
            assert any(hint in lowered for hint in ERROR_HINTS), (
                label, "unhelpful diagnostic", text,
            )
            if static_case:
                assert any(hint in lowered for hint in STATIC_HINTS), (
                    label, "missing static-subset diagnostic", text,
                )
            assert "\x1b" not in text, (label, "ANSI in diagnostic", repr(text))
            assert fx.gets == 0, (label, "provider discovery", fx.gets)
            assert fx.posts == 0, (label, "provider POST", fx.posts)
            assert fx.requests == [], (label, fx.requests)
            assert fx.active == 0, (label, fx.active)
            assert not sentinel_js.exists(), (label, "JavaScript was evaluated")
            assert not sentinel_tool.exists(), (label, "tool command executed")
            assert {entry.name for entry in cwd.iterdir()} == entries_before, (
                label, "manifest rejection created a file",
            )


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_swarm_manifest.py ./term-llm")
    binary = sys.argv[1]
    test_valid_static_roster(binary)
    test_board_tool_selection(binary)
    test_rejected_manifests(binary)
    print(
        "OK: static swarm rosters expand counts/prompts/models, board tools "
        "toggle, and executable/invalid manifests fail before provider traffic"
    )


if __name__ == "__main__":
    main()
