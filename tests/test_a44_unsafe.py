#!/usr/bin/env python3
"""Exercise Blood's offline usage file boundary using only synthetic logs."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def record(model, tokens, cost):
    row = {
        "timestamp": "2026-12-28T12:00:00Z",
        "model": model,
        "provider": "fixture-provider",
        "input_tokens": tokens,
        "output_tokens": 1,
        "cost_usd": cost,
    }
    return (json.dumps(row) + "\n").encode("ascii")


def run(binary, root, **overrides):
    env = {
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_STATE_HOME": str(root / "state"),
        "XDG_RUNTIME_DIR": str(root / "runtime"),
        "TERM_LLM_CONFIG": str(root / "config" / "term-llm" / "config.yaml"),
        "TMPDIR": str(root / "tmp"),
        "TZ": "UTC",
    }
    env.update(overrides)
    return subprocess.run(
        [binary, "usage", "-p", "term-llm", "--since", "20261228", "--until", "20261228", "--json"],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )


def put_log(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def assert_rejected(result, decoy):
    assert result.returncode > 0, result
    assert result.stdout == "", result
    assert result.stderr.strip() and decoy not in result.stderr, result


def check(binary, root):
    (root / "tmp").mkdir()
    (root / "runtime").mkdir(mode=0o700)
    config = root / "config" / "term-llm" / "config.yaml"
    put_log(config, b"{}\n")

    usage = root / "data" / "term-llm" / "usage"
    put_log(usage / "good.jsonl", record("regular-model", 9, 0.125))
    decoys = root / "decoys"
    decoy = record("ignored-decoy", 900, 5.0)
    target = decoys / "target.jsonl"
    put_log(target, decoy)
    (usage / "linked.jsonl").symlink_to(target)
    os.link(target, usage / "hard-linked.jsonl")
    put_log(usage / "nested.jsonl" / "child.jsonl", decoy)
    put_log(usage / "wrong-suffix.jsonl.bak", decoy)
    os.mkfifo(usage / "idle.jsonl", mode=0o600)

    # One FIFO has no writer (a blocking open would hang). The other holds a
    # valid decoy row so a mistaken nonblocking read cannot pass unnoticed.
    seeded = usage / "seeded.jsonl"
    os.mkfifo(seeded, mode=0o600)
    reader = os.open(seeded, os.O_RDONLY | os.O_NONBLOCK)
    try:
        writer = os.open(seeded, os.O_WRONLY | os.O_NONBLOCK)
        try:
            written = os.write(writer, decoy)
            assert written == len(decoy)
            result = run(binary, root)
            assert result.returncode == 0, result
            report = json.loads(result.stdout)
            assert len(report["daily"]) == 1, report
            assert report["daily"][0]["date"] == "2026-12-28", report
            totals = report["totals"]
            assert totals["totalTokens"] == 10, totals
            assert totals["totalCost"] == 0.125, totals
            assert totals["modelsUsed"] == ["regular-model"], totals
            assert "ignored-decoy" not in result.stdout + result.stderr, result
        finally:
            os.close(writer)
        assert os.read(reader, len(decoy)) == decoy, "usage consumed the FIFO's contents"
    finally:
        os.close(reader)

    linked_data = root / "linked-data"
    (linked_data / "term-llm").mkdir(parents=True)
    (linked_data / "term-llm" / "usage").symlink_to(decoys, target_is_directory=True)
    assert_rejected(run(binary, root, XDG_DATA_HOME=str(linked_data)), "ignored-decoy")

    # These relative paths would find valid decoys if resolved against cwd.
    # A populated absolute HOME also catches a silent fallback on relative XDG.
    put_log(root / "relative-data" / "term-llm" / "usage" / "decoy.jsonl", decoy)
    put_log(root / "home" / ".local" / "share" / "term-llm" / "usage" / "decoy.jsonl", decoy)
    assert_rejected(run(binary, root, XDG_DATA_HOME="relative-data"), "ignored-decoy")
    assert_rejected(run(binary, root, XDG_DATA_HOME="", HOME="home"), "ignored-decoy")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="a44-unsafe-") as directory:
        check(Path(sys.argv[1]).resolve(strict=True), Path(directory).resolve())
    print("OK: offline usage ignores unsafe leaves and rejects unsafe roots")
