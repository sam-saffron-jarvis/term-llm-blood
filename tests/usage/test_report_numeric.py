#!/usr/bin/env python3
"""Offline usage: recorded-cost precision, filtered warnings, and atomic overflow errors."""

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile


DAY = "2026-12-28"
PREVIOUS_DAY = "2026-12-27"
MAX_TOKENS = (1 << 63) - 1


def row(model, *, day=DAY, **fields):
    return {"timestamp": f"{day}T12:00:00Z", "model": model, **fields}


def run_usage(binary, rows, *flags, since="20261228", as_json=True):
    with tempfile.TemporaryDirectory(prefix="a44-numeric-") as tmp:
        root = Path(tmp)
        env = {"LANG": "C", "TZ": "UTC"}
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / var.lower()
            directory.mkdir(mode=0o700)
            env[var] = str(directory)
        config = root / "config.yaml"
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)
        log_dir = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage"
        log_dir.mkdir(parents=True)
        (log_dir / "fixture.jsonl").write_text(
            "".join(json.dumps(item, allow_nan=False) + "\n" for item in rows),
            encoding="utf-8",
        )
        args = [str(binary), "usage", "-p", "term-llm", "--since", since,
                "--until", "20261228"]
        if as_json:
            args.append("--json")
        return subprocess.run(
            [*args, *flags], cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=10,
        )


def invalid_constant(value):
    raise AssertionError(f"non-JSON numeric constant: {value}")


def successful_json(result):
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout, parse_constant=invalid_constant)


def assert_cost(value, expected):
    assert type(value) in (int, float), value
    assert math.isclose(value, expected, rel_tol=1e-12, abs_tol=1e-12), (value, expected)


def assert_missing_cost_warning(result, *models):
    warning = result.stderr.lower()
    assert "warn" in warning and ("cost" in warning or "pric" in warning), result.stderr
    assert not any(model in warning for model in models), result.stderr
    assert "fixture.jsonl" not in warning and "a44-numeric-" not in warning, result.stderr


def check_recorded_cost(binary):
    paid = [row("fixture-metered", input_tokens=2, cost_usd=0.004) for _ in range(3)]
    missing = [
        row("fixture-omitted-price", input_tokens=13),
        row("fixture-zero-price", output_tokens=7, cost_usd=0),
        row("fixture-negative-price", cache_read_tokens=11, cost_usd=-0.25),
    ]
    result = run_usage(binary, [*paid, *missing])
    report = successful_json(result)
    assert_missing_cost_warning(result, *(item["model"] for item in missing))
    assert len(report["daily"]) == 1, report
    daily = report["daily"][0]
    assert daily["date"] == DAY, daily
    for group in (daily, report["totals"]):
        assert group["inputTokens"] == 19 and group["outputTokens"] == 7, group
        assert group["cacheReadTokens"] == 11 and group["totalTokens"] == 37, group
        assert_cost(group["totalCost"], 0.012)
    by_model = {item["model"]: item for item in daily["breakdown"]}
    assert_cost(by_model["fixture-metered"]["cost"], 0.012)
    for item, counter, count in zip(missing, ("inputTokens", "outputTokens", "cacheReadTokens"), (13, 7, 11)):
        entry = by_model[item["model"]]
        assert entry[counter] == count, entry
        assert_cost(entry["cost"], 0)

    external = row("fixture-external-unpriced", input_tokens=17, tracked_externally_by="fixture-tracker")
    outside = row("fixture-outside-unpriced", day=PREVIOUS_DAY, output_tokens=29)
    rows = [*paid, external, outside]
    result = run_usage(binary, rows)
    report = successful_json(result)
    assert not result.stderr.strip(), result.stderr
    assert report["totals"]["totalTokens"] == 6, report
    assert_cost(report["totals"]["totalCost"], 0.012)

    result = run_usage(binary, rows, "--include-external")
    report = successful_json(result)
    assert_missing_cost_warning(result, external["model"], outside["model"])
    assert report["totals"]["totalTokens"] == 23, report
    assert_cost(report["totals"]["totalCost"], 0.012)

    human = run_usage(binary, paid, as_json=False)
    assert human.returncode == 0, (human.returncode, human.stdout, human.stderr)
    assert "$0.01" in human.stdout and "$0.00" not in human.stdout, human.stdout
    assert not human.stderr.strip(), human.stderr


def check_overflow(binary):
    # An exact signed-i64 boundary must survive parsing and rendering before
    # the overflow controls can distinguish a rejection from skipped rows.
    max_input = row("fixture-max", input_tokens=MAX_TOKENS, cost_usd=0.125)
    report = successful_json(run_usage(binary, [max_input]))
    assert type(report["totals"]["totalTokens"]) is int, report
    assert report["totals"]["totalTokens"] == MAX_TOKENS, report

    huge = row("fixture-huge-cost", input_tokens=1, cost_usd=1e308)
    report = successful_json(run_usage(binary, [huge]))
    assert_cost(report["totals"]["totalCost"], 1e308)

    prior = row("fixture-valid-day", day=PREVIOUS_DAY, input_tokens=1, cost_usd=0.125)
    cases = {
        "one counter overflows across days": [prior, max_input],
        "total tokens overflow within one day": [
            prior, max_input, row("fixture-cache", cache_read_tokens=1, cost_usd=0.125),
        ],
        "total tokens overflow across days": [
            row("fixture-output", day=PREVIOUS_DAY, output_tokens=1, cost_usd=0.125), max_input,
        ],
        "finite row costs sum to infinity": [prior, huge, huge],
    }
    for name, rows in cases.items():
        result = run_usage(binary, rows, since="20261227")
        assert result.returncode > 0, (name, result.returncode, result.stdout, result.stderr)
        assert result.stdout == "", (name, result.stdout)
        assert result.stderr.strip(), name


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    executable = Path(sys.argv[1]).resolve(strict=True)
    check_recorded_cost(executable)
    check_overflow(executable)
    print("OK: offline usage keeps unpriced tokens, sums before rounding, and rejects overflow")
