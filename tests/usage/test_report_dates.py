#!/usr/bin/env python3
"""Exercise offline usage windows with synthetic term-llm JSONL records."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile


DAY = timedelta(days=1)


def utc_today():
    return datetime.now(timezone.utc).date()


def seed(log, samples):
    rows = [
        {
            "timestamp": stamp,
            "provider": "fixture",
            "model": "fixture-model",
            "input_tokens": tokens,
            "cost_usd": tokens / 256,
        }
        for stamp, tokens in samples
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def read_usage(binary, cwd, env, *bounds):
    result = subprocess.run(
        [binary, "usage", "-p", "term-llm", "--json", *bounds],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, (bounds, result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def check_report(report, options):
    actual = [
        (day["date"], day["inputTokens"], day["totalTokens"], day["totalCost"])
        for day in report["daily"]
    ]
    expected = [[(day, n, n, n / 256) for day, n in option] for option in options]
    assert actual in expected, (actual, expected)
    tokens = sum(row[1] for row in actual)
    totals = report["totals"]
    assert (totals["inputTokens"], totals["totalTokens"], totals["totalCost"]) == (
        tokens, tokens, tokens / 256,
    ), totals


def check_calendar_windows(binary, cwd, env, log):
    anchor = utc_today()
    days = [(anchor + i * DAY, 1 << (i + 9)) for i in range(-9, 4)]
    seed(log, [(f"{day.isoformat()}T12:00:00Z", n) for day, n in days])
    early = anchor - 8 * DAY
    late = anchor + 2 * DAY
    for args, fixed_start, fixed_end in (
        ((), None, None),
        (("--since", early.strftime("%Y%m%d")), early, None),
        (("--until", late.strftime("%Y%m%d")), None, late),
    ):
        before = utc_today()
        report = read_usage(binary, cwd, env, *args)
        after = utc_today()
        # A child launched around UTC midnight can legitimately use either date.
        options = []
        for today in sorted({before, after}):
            lower = fixed_start if fixed_start is not None else today - 6 * DAY
            upper = fixed_end if fixed_end is not None else today
            options.append([(day.isoformat(), n) for day, n in days if lower <= day <= upper])
        check_report(report, options)


def check_explicit_edges(binary, cwd, env, log):
    seed(log, [
        ("2024-02-28T23:59:59.999999999Z", 1),  # Before inclusive start.
        ("2024-02-29T00:00:00Z", 2),
        ("2024-02-29T23:59:58.999999999Z", 4),
        ("2024-02-29T23:59:59Z", 8),
        ("2024-02-29T23:59:59.000000001Z", 16),  # After inclusive end.
        ("2024-02-28T16:30:00-07:30", 32),  # Exact UTC start, previous label.
        ("2024-03-01T05:44:59+05:45", 64),  # Exact UTC end, next label.
        ("2024-02-29T05:44:59.999999999+05:45", 128),  # In label, before start.
        ("2024-02-29T16:30:00-07:30", 256),  # In label, after end.
    ])
    # Explicit YYYYMMDD bounds are UTC even when the process is not.
    env = dict(env, TZ="Etc/GMT+3")
    report = read_usage(binary, cwd, env, "--since", "20240229", "--until", "20240229")
    check_report(report, [[("2024-02-28", 32), ("2024-02-29", 14), ("2024-03-01", 64)]])
    reversed_report = read_usage(binary, cwd, env, "--since", "20240301", "--until", "20240229")
    assert reversed_report == {"daily": [], "totals": {}}, reversed_report


def check(binary):
    with tempfile.TemporaryDirectory(prefix="term-llm-a44-dates-") as directory:
        root = Path(directory)
        env = {"TZ": "UTC", "LC_ALL": "C"}
        for name in (
            "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
        ):
            path = root / name
            path.mkdir(mode=0o700)
            env[name] = str(path)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)
        log = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage" / "fixture.jsonl"
        log.parent.mkdir(parents=True)
        cwd = root / "cwd"
        cwd.mkdir()
        check_calendar_windows(binary, cwd, env, log)
        check_explicit_edges(binary, cwd, env, log)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: offline usage date defaults, UTC edges, timestamp offsets, and fractions")
