#!/usr/bin/env python3
"""Check offline usage JSON grouping against shuffled Go-format JSONL rows.

Run with python3 -B tests/usage/test_report_grouping.py /absolute/path/to/term-llm.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def row(timestamp, model, provider, counts, cost, **extra):
    return {
        "timestamp": timestamp,
        "session_id": "fixture-same-session",
        "model": model,
        "provider": provider,
        "input_tokens": counts[0],
        "output_tokens": counts[1],
        "cache_write_tokens": counts[2],
        "cache_read_tokens": counts[3],
        "cost_usd": cost,
        **extra,
    }


def counters(input_tokens, output_tokens, cache_write, cache_read):
    return {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "cacheWriteTokens": cache_write,
        "cacheReadTokens": cache_read,
    }


def summary(counts, total, cost, models):
    return {
        **counters(*counts),
        "reasoningTokens": 0,
        "totalTokens": total,
        "totalCost": cost,
        "modelsUsed": models,
    }


def model_summary(model, counts, cost):
    return {"model": model, **counters(*counts), "cost": cost}


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a44-grouping-") as temp:
        root = Path(temp).resolve()
        env = {"TZ": "UTC", "LC_ALL": "C"}
        for key, name in (
            ("HOME", "home"),
            ("XDG_CONFIG_HOME", "config"),
            ("XDG_DATA_HOME", "data"),
            ("XDG_CACHE_HOME", "cache"),
            ("XDG_STATE_HOME", "state"),
            ("XDG_RUNTIME_DIR", "runtime"),
            ("TMPDIR", "tmp"),
        ):
            path = root / name
            path.mkdir(mode=0o700)
            env[key] = str(path)
        config = root / "config" / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text("{}\n", encoding="utf-8")
        env["TERM_LLM_CONFIG"] = str(config)

        logs = root / "data" / "term-llm" / "usage"
        logs.mkdir(parents=True)
        repeated = row("2026-12-28T18:00:00Z", "zeta", "first-provider", (8, 3, 7, 9), 0.0625)
        # Order models by instant, not by input order or local clock time.
        # The first two rows record Dec 29 locally, although both are Dec 28 UTC.
        shuffled = [
            row("2026-12-29T00:10:00+01:00", "alpha", "second-provider", (0, 0, 6, 11), 0.015625),
            row("2026-12-29T01:00:00+04:00", "", "middle-provider", (3, 7, 5, 2), 0.03125),
            repeated,
            row("2026-12-28T13:00:00Z", "alpha", "second-provider", (40, 20, 0, 2), 0.25),
        ]
        replayed = [
            row("2026-12-29T08:00:00Z", "", "", (0, 2, 0, 1), 0.0078125),
            row("2026-12-28T10:00:00Z", "zeta", "first-provider", (10, 4, 35, 9), 0.125,
                cache_write_1h_tokens=23),
            repeated,  # Even identical stored calls count twice.
        ]
        for name, rows in (("a-shuffled.jsonl", shuffled), ("b-replayed.jsonl", replayed)):
            (logs / name).write_text(
                "".join(json.dumps(entry) + "\n" for entry in rows), encoding="utf-8"
            )

        expected = {
            "daily": [
                {
                    "date": "2026-12-28",
                    **summary((66, 30, 49, 29), 174, 0.5, ["zeta", "alpha"]),
                    # Alpha has higher input + output despite zeta's higher all-token count.
                    "breakdown": [
                        model_summary("alpha", (40, 20, 0, 2), 0.25),
                        model_summary("zeta", (26, 10, 49, 27), 0.25),
                    ],
                },
                {
                    "date": "2026-12-29",
                    **summary((3, 9, 11, 14), 37, 0.0546875, ["middle-provider", "alpha"]),
                    "breakdown": [
                        model_summary("middle-provider", (3, 7, 5, 2), 0.03125),
                        model_summary("unknown", (0, 2, 0, 1), 0.0078125),
                        model_summary("alpha", (0, 0, 6, 11), 0.015625),
                    ],
                },
            ],
            "totals": summary((69, 39, 60, 43), 211, 0.5546875, ["alpha", "middle-provider", "zeta"]),
        }
        for flags in ([], ["--breakdown=false"]):
            result = subprocess.run(
                [str(binary), "usage", "-p", "term-llm", "--since", "20261228",
                 "--until", "20261229", "--json", *flags],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", timeout=10,
            )
            assert result.returncode == 0, (flags, result.returncode, result.stdout, result.stderr)
            report = json.loads(result.stdout)
            assert report == expected, (flags, report, expected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: usage reports daily/model grouping, cached tokens and totals")
