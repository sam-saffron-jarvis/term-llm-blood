#!/usr/bin/env python3
"""Offline usage reads only direct JSONL files under the selected data home."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


DATE = "2026-12-28"


def write_row(path, model, tokens, cost):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({
            "timestamp": f"{DATE}T12:00:00Z",
            "model": model,
            "provider": "fixture-provider",
            "input_tokens": tokens,
            "output_tokens": 1,
            "cost_usd": cost,
        }) + "\n",
        encoding="utf-8",
    )


def report(binary, cwd, env, case):
    result = subprocess.run(
        [
            binary, "usage", "-p", "term-llm",
            "--since", "20261228", "--until", "20261228", "--json",
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, (case, result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def assert_selected(data, case, model, tokens, cost):
    assert [day["date"] for day in data["daily"]] == [DATE], (case, data)
    for counts in (data["daily"][0], data["totals"]):
        assert counts["modelsUsed"] == [model], (case, counts)
        assert counts["inputTokens"] == tokens, (case, counts)
        assert counts["outputTokens"] == 1, (case, counts)
        assert counts["totalTokens"] == tokens + 1, (case, counts)
        assert counts["totalCost"] == cost, (case, counts)


def seed_source(base, model, tokens, cost):
    usage = base / "term-llm" / "usage"
    selected = usage / f"{DATE}.jsonl"
    write_row(selected, model, tokens, cost)
    write_row(usage / "nested" / "decoy.jsonl", "nested-decoy", 1001, 4.0)
    write_row(usage / "decoy.jsonl.bak", "suffix-decoy", 1002, 8.0)
    write_row(usage.parent / "sibling.jsonl", "sibling-decoy", 1003, 16.0)
    write_row(base / "fixture-other" / "usage" / "decoy.jsonl", "other-app-decoy", 1004, 32.0)
    return selected


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a44-sources-") as tmp:
        root = Path(tmp).resolve()
        env = {"TZ": "UTC", "LC_ALL": "C"}
        for name in (
            "HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS",
            "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
        ):
            directory = root / name.lower()
            directory.mkdir(mode=0o700)
            env[name] = str(directory)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)
        cwd = root / "cwd"
        cwd.mkdir(mode=0o700)

        xdg = root / "xdg-data-home"
        home = Path(env["HOME"]) / ".local" / "share"
        xdg_row = seed_source(xdg, "selected-xdg", 20, 0.125)
        seed_source(home, "selected-home", 40, 0.375)
        for other in (cwd, Path(env["XDG_DATA_DIRS"]), Path(env["XDG_STATE_HOME"])):
            write_row(
                other / "term-llm" / "usage" / "decoy.jsonl",
                "other-source-decoy", 1005, 64.0,
            )

        explicit = dict(env, XDG_DATA_HOME=str(xdg))
        data = report(binary, cwd, explicit, "explicit")
        assert_selected(data, "explicit", "selected-xdg", 20, 0.125)
        for case, fallback in (("unset", env), ("empty", dict(env, XDG_DATA_HOME=""))):
            data = report(binary, cwd, fallback, case)
            assert_selected(data, case, "selected-home", 40, 0.375)

        # An explicit data home never falls through to HOME, even without
        # eligible JSONL files or without a usage directory at all.
        xdg_row.unlink()
        no_rows = {"daily": [], "totals": {}}
        assert report(binary, cwd, explicit, "only decoys in usage directory") == no_rows
        missing = root / "no-usage"
        missing.mkdir(mode=0o700)
        absent = dict(env, XDG_DATA_HOME=str(missing))
        assert report(binary, cwd, absent, "missing usage directory") == no_rows


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: offline usage selects one data home and excludes decoys")
