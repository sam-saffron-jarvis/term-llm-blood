#!/usr/bin/env python3
"""Direct mcp run with several calls on one stdio connection:
python3 -B tests/mcp/test_mcp_multi.py ./term-llm."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
BINARY = Path(sys.argv[1]).resolve(strict=True)


def check_wire(records):
    # One server process for the whole run: a single initialize handshake.
    init = [r for r in records if r.get("method") == "initialize"]
    assert len(init) == 1, records
    assert isinstance(init[0].get("id"), int) and not isinstance(init[0]["id"], bool), init[0]
    assert isinstance(init[0].get("params"), dict), init[0]

    # initialized notification carries no id and follows initialize.
    names = [r.get("method") for r in records]
    assert "notifications/initialized" in names, records
    assert names.index("initialize") < names.index("notifications/initialized"), names
    for record in records:
        if record.get("method") == "notifications/initialized":
            assert "id" not in record, record

    # Request ids are unique and strictly ordered on the shared stream.
    ids = []
    for record in records:
        if "id" in record:
            rid = record["id"]
            assert isinstance(rid, (int, float)) and not isinstance(rid, bool), record
            ids.append(rid)
    assert ids == sorted(set(ids)), ids

    # Catalogue is fetched before any tool call.
    calls_at = [i for i, r in enumerate(records) if r.get("method") == "tools/call"]
    lists_at = [i for i, r in enumerate(records) if r.get("method") == "tools/list"]
    assert calls_at and lists_at, names
    assert max(lists_at) < min(calls_at), names

    calls = [records[i]["params"] for i in calls_at]
    assert [c.get("name") for c in calls] == ["add", "echo", "echo", "add"], calls

    for c in calls:
        assert isinstance(c.get("arguments"), dict), c
    first, echo1, echo2, last = (c["arguments"] for c in calls)

    # key=value numeric detection yields JSON numbers, not strings.
    assert set(first) == {"a", "b"}, first
    assert type(first["a"]) in (int, float) and type(first["b"]) in (int, float), first
    assert first == {"a": 35, "b": 7}, first
    assert last == {"a": 2, "b": 3}, last

    # echo keeps a string scalar and a nested JSON object with native types.
    assert type(echo1.get("value")) is str and echo1["value"] == "hello", echo1
    nested = echo2.get("value")
    assert isinstance(nested, dict), echo2
    assert nested == {"n": 2, "ok": True, "items": [1, "x", None]}, nested
    assert type(nested["n"]) is int and type(nested["ok"]) is bool, nested
    assert nested["items"][2] is None, nested


def main():
    with tempfile.TemporaryDirectory(prefix="blood-mcp-multi-") as tmp:
        root = Path(tmp)
        home = root / "home"
        config = home / ".config/term-llm/mcp.json"
        config.parent.mkdir(parents=True)
        log = root / "wire.jsonl"
        config.write_text(json.dumps({"servers": {"demo": {
            "command": "python3",
            "args": [str(FIXTURE), str(log)],
            "env": {},
        }}}), encoding="utf-8")

        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(root),
        }
        nested = '{"value":{"n":2,"ok":true,"items":[1,"x",null]}}'
        result = subprocess.run(
            [str(BINARY), "mcp", "run", "demo",
             "add", "a=35", "b=7",
             "echo", "value=hello",
             "echo", nested,
             "add", "a=2", "b=3"],
            cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=15,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)

        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
        check_wire(records)

        # Outputs are emitted in call order on the same connection.
        lines = [line.strip() for line in result.stdout.splitlines()
                 if line.strip() and not line.strip().startswith("---")]
        expected = ["42", "hello", '{"n": 2, "ok": true, "items": [1, "x", null]}', "5"]
        assert lines == expected, (lines, expected, result.stdout)


if __name__ == "__main__":
    main()
    print("OK: mcp run multiple calls reuse one connection in wire order with JSON types")
