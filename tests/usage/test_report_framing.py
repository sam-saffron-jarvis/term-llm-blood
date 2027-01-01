#!/usr/bin/env python3
"""Check physical JSONL framing and atomic failure at the usage line limit."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


DAY = "2026-12-28"
MIB = 1024 * 1024


def row(model, input_tokens, cost):
    return json.dumps(
        {
            "timestamp": f"{DAY}T12:00:00Z",
            "provider": "fixture-provider",
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": 1,
            "cost_usd": cost,
        },
        separators=(",", ":"),
    ).encode("ascii")


def padded_row(record, size):
    # Make the payload valid JSON regardless of length, with no embedded LF.
    prefix = record[:-1] + b',"fixture_padding":"'
    suffix = b'"}'
    return prefix + b"x" * (size - len(prefix) - len(suffix)) + suffix


def check(binary):
    with TemporaryDirectory(prefix="a44-framing-") as temp:
        root = Path(temp)
        env = {"TZ": "UTC", "LC_ALL": "C"}
        for name in (
            "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
        ):
            path = root / name.lower()
            path.mkdir(mode=0o700)
            env[name] = str(path)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)
        cwd = root / "cwd"
        cwd.mkdir()
        logs = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage"
        logs.mkdir(parents=True)

        def run():
            return subprocess.run(
                [str(binary), "usage", "-p", "term-llm", "--since", "20261228",
                 "--until", "20261228", "--json"],
                cwd=cwd, env=env, capture_output=True, timeout=30,
            )

        first = logs / "first.jsonl"
        second = logs / "second.jsonl"
        crlf = row("crlf", 2, 0.125) + b"\r\n"
        spanning = padded_row(row("spanning", 4, 0.25), MIB + 13)
        # Either traversal order must preserve both physical files' final rows.
        first.write_bytes(crlf + spanning + b"\r\n" + row("first-eof", 8, 0.5))
        second.write_bytes(row("second-eof", 16, 1.0))

        result = run()
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        report = json.loads(result.stdout)
        assert [day["date"] for day in report["daily"]] == [DAY], report
        for counts in (report["totals"], report["daily"][0]):
            assert (counts["inputTokens"], counts["outputTokens"],
                    counts["totalTokens"], counts["totalCost"]) == (30, 4, 34, 1.875), counts
        breakdown = report["daily"][0]["breakdown"]
        assert len(breakdown) == 4, breakdown
        assert {item["model"]: item["inputTokens"] for item in breakdown} == {
            "crlf": 2, "spanning": 4, "first-eof": 8, "second-eof": 16,
        }, breakdown

        # The valid prefix must be encountered before the oversized line,
        # regardless of filesystem order. Even that prefix must not be reported.
        second.unlink()
        oversized = padded_row(row("oversized", 32, 2.0), 10 * MIB + 1)
        first.write_bytes(crlf + oversized + b"\n")
        result = run()
        assert result.returncode > 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == b"", result.stdout
        assert result.stderr.strip(), "expected a line-limit error on stderr"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: usage JSONL chunk/CRLF/EOF framing and atomic oversize rejection")
