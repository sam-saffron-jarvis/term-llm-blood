#!/usr/bin/env python3
"""A44/g30: report isolated local usage with either CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


DAY = "2026-12-28"


def seed_usage(directory):
    directory.mkdir(parents=True)
    direct = {
        "timestamp": f"{DAY}T10:00:00Z",
        "model": "fixture-direct",
        "provider": "openai",
        "input_tokens": 150,
        "output_tokens": 50,
        "cost_usd": 0.125,
    }
    external = {
        "timestamp": f"{DAY}T14:00:00Z",
        "model": "fixture-external",
        "provider": "claude-bin",
        "input_tokens": 80,
        "output_tokens": 20,
        "cost_usd": 0.375,
        "tracked_externally_by": "claude-code",
    }
    prior_day = "2026-12-27"
    prior = {**direct, "timestamp": f"{prior_day}T12:00:00Z", "cost_usd": 1.0}
    for day, rows in ((DAY, (direct, external)), (prior_day, (prior,))):
        (directory / f"{day}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
        )


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a44-usage-") as tmp:
        root = Path(tmp).resolve()
        cwd = root / "workspace"
        cwd.mkdir(mode=0o700)
        env = {
            "PATH": os.defpath,
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TZ": "UTC",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key, name in {
            "HOME": "home",
            "XDG_CONFIG_HOME": "config",
            "XDG_CACHE_HOME": "cache",
            "XDG_DATA_HOME": "data",
            "XDG_STATE_HOME": "state",
            "XDG_RUNTIME_DIR": "runtime",
            "XDG_CONFIG_DIRS": "config-dirs",
            "XDG_DATA_DIRS": "data-dirs",
            "TMPDIR": "tmp",
        }.items():
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.write_text("{}\n", encoding="utf-8")
        config.chmod(0o600)
        env["TERM_LLM_CONFIG"] = str(config)
        seed_usage(Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage")

        def check(extra, expected_tokens, expected_cost):
            result = subprocess.run(
                [str(exe), "usage", "-p", "term-llm", "--since", "20261228",
                 "--until", "20261228", "--json", *extra],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=15,
            )
            assert result.returncode == 0, (
                extra, result.returncode, result.stdout, result.stderr,
            )
            report = json.loads(result.stdout)
            daily = report["daily"]
            assert [row["date"] for row in daily] == [DAY], daily
            for summary in (report["totals"], daily[0]):
                assert (summary["totalTokens"], summary["totalCost"]) == (
                    expected_tokens, expected_cost,
                ), (extra, summary)

        check((), 200, 0.125)
        check(("--include-external",), 300, 0.50)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_report_journey.py /absolute/executable")
    journey(Path(sys.argv[1]))
    print("OK: local usage date filtering and external accounting")
