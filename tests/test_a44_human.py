#!/usr/bin/env python3
"""Exercise the offline Blood usage table with two synthetic Go-format records."""

import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def assert_cost_row(lines, label, cost, output):
    rows = [line for line in lines if re.match(label, line)]
    assert len(rows) == 1, (label, output)
    assert rows[0].split()[-1] == cost, (label, cost, rows[0])
    return lines.index(rows[0])


def exercise(binary):
    with TemporaryDirectory(prefix="a44-human-") as directory:
        root = Path(directory)
        env = {
            "PATH": "/usr/bin:/bin",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "LC_ALL": "C.UTF-8",
            "TZ": "UTC",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
        ):
            private = root / key.lower()
            private.mkdir(mode=0o700)
            env[key] = str(private)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)

        cwd = root / "cwd"
        cwd.mkdir(mode=0o700)
        logs = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage"
        logs.mkdir(parents=True)
        rows = (
            {"timestamp": "2026-12-28T10:00:00Z", "provider": "anthropic",
             "model": "fixture-amber", "input_tokens": 80, "output_tokens": 20,
             "cache_write_tokens": 4, "cache_read_tokens": 2, "cost_usd": 0.25},
            {"timestamp": "2026-12-28T12:00:00Z", "provider": "openai",
             "model": "fixture-indigo\x1b[31m\x07\u009b0m", "input_tokens": 40,
             "output_tokens": 10, "cache_write_tokens": 8, "cache_read_tokens": 3,
             "cost_usd": 0.50},
        )
        (logs / "2026-12-28.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=True) + "\n" for row in rows),
            encoding="utf-8",
        )
        result = subprocess.run(
            [binary, "usage", "-p", "term-llm", "--since", "20261227", "--until", "20261229"],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )

    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    for stream in (result.stdout, result.stderr):
        for control in (b"\x1b", b"\x07", "\u009b".encode("utf-8")):
            assert control not in stream, (control, stream)

    output = result.stdout.decode("utf-8")
    lines = [" ".join(line.split()) for line in output.splitlines()]
    assert any(re.search(r"\b2026-12-27\b.*\b2026-12-29\b", line) for line in lines), output
    assert any(re.search(r"\bDate\b.*\bInput\b.*\bOutput\b.*\bCache Write\b.*\bCache Read\b.*\bCost\b", line)
               for line in lines), output
    day = assert_cost_row(lines, r"^2026-12-28\s", "$0.75", output)
    amber = assert_cost_row(lines, r"^fixture-amber\s", "$0.25", output)
    indigo = assert_cost_row(lines, r"^fixture-indigo\b", "$0.50", output)
    subtotal = assert_cost_row(lines, r"^term-llm\s", "$0.75", output)
    grand = assert_cost_row(lines, r"^Total\s", "$0.75", output)
    assert day < min(amber, indigo) < max(amber, indigo) < subtotal < grand, output


def main():
    if len(sys.argv) != 2:
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_absolute() or not binary.is_file():
        sys.exit("Expected an absolute path to a CLI executable")
    exercise(str(binary))
    print("OK: offline human usage shows the date range, model costs, and totals safely")


if __name__ == "__main__":
    main()
