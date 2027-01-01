#!/usr/bin/env python3
"""A44: bad local usage rows must not affect or leak into offline reports.

Run with python3 -B tests/usage/test_report_invalid_rows.py /absolute/path/to/blood-term-llm.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def row(**fields):
    return json.dumps({"timestamp": "2026-12-28T12:30:00Z", "provider": "fixture", **fields}).encode(
        "utf-8"
    )


def check(binary, root):
    env = {"TERM": "dumb", "NO_COLOR": "1", "LC_ALL": "C.UTF-8", "TZ": "UTC",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, name in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime"),
                      ("TMPDIR", "tmp"), ("PATH", "bin")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    config.write_text("{}\n", encoding="utf-8")
    env["TERM_LLM_CONFIG"] = str(config)
    cwd = root / "cwd"
    cwd.mkdir()
    usage = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage"
    usage.mkdir(parents=True)

    bad_json = row(model="BADJSON", input_tokens=101, cost_usd=4) + b" RAWTRAIL"
    bad_utf8 = row(model="BADUTF8", input_tokens=102, cost_usd=4,
                   prompt="RAWBYTE").replace(b"RAWBYTE", b"RAWBYTE\xff")
    (usage / "2026-12-28.jsonl").write_bytes(b"\n".join([
        bad_json,
        row(model="good-a", input_tokens=11, output_tokens=7, cost_usd=0.125,
            session_id="PRIVSESSIONA", prompt="PRIVPROMPTA"),
        bad_utf8,
        row(model="BADCOUNT", input_tokens="WRONGTYPE", output_tokens=103, cost_usd=4),
        row(model="BADCOST", input_tokens=104, cost_usd=True),
        row(model="BADTRACK", input_tokens=105, cost_usd=4, tracked_externally_by=[]),
        row(model="BADTIME", input_tokens=106, cost_usd=4, timestamp=20261228),
        row(model=["BADMODEL"], input_tokens=107, cost_usd=4),
        row(model="ZEROONLY", input_tokens=0, output_tokens=0, cache_write_tokens=0,
            cache_read_tokens=0, cache_write_1h_tokens=50, cost_usd=4),
        row(model="good-b", input_tokens=None, cache_write_tokens=3, cache_read_tokens=2,
            cost_usd=0.375, session_id="PRIVSESSIONB", prompt="PRIVPROMPTB"),
        b'{"timestamp": "2026-12-28T12:30:00Z", "model": "RAWINCOMPLETE",',
    ]) + b"\n")

    def usage_report(*flags):
        result = subprocess.run(
            [str(binary), "usage", "-p", "term-llm", "--since", "20261228",
             "--until", "20261228", "--include-external", *flags],
            cwd=cwd, env=env, capture_output=True, timeout=15,
        )
        for stream in (result.stdout, result.stderr):
            for marker in (b"BADJSON", b"RAWTRAIL", b"BADUTF8", b"RAWBYTE", b"\xff",
                           b"BADCOUNT", b"WRONGTYPE", b"BADCOST", b"BADTRACK", b"BADTIME",
                           b"BADMODEL", b"ZEROONLY", b"PRIVSESSION", b"PRIVPROMPT",
                           b"RAWINCOMPLETE"):
                assert marker not in stream, ("usage exposed a fixture marker", marker)
        assert result.returncode == 0, (flags, result.returncode)
        return result.stdout.decode("utf-8")

    report = json.loads(usage_report("--json"))
    assert len(report["daily"]) == 1, report["daily"]
    day = report["daily"][0]
    assert day["date"] == "2026-12-28", day
    for summary in (day, report["totals"]):
        assert summary["inputTokens"] == 11, summary
        assert summary["outputTokens"] == 7, summary
        assert summary["cacheWriteTokens"] == 3, summary
        assert summary["cacheReadTokens"] == 2, summary
        assert summary["totalCost"] == 0.50, summary
        assert sorted(summary["modelsUsed"]) == ["good-a", "good-b"], summary
    assert [entry["model"] for entry in day["breakdown"]] == ["good-a", "good-b"], day

    text = usage_report()
    for marker in ("good-a", "good-b", "$0.50"):
        assert marker in text, ("usage summary omitted fixture data", marker)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    with tempfile.TemporaryDirectory(prefix="a44-invalid-rows-") as directory:
        check(Path(sys.argv[1]), Path(directory))
