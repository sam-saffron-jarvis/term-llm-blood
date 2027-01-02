#!/usr/bin/env python3
"""Usage flag parsing and offline-only provider selection."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


DAY = "20240229"
NEXT_DAY = "20240301"
DATES = ("--since", DAY, "--until", DAY)
LOCAL = ("-p", "term-llm")
LIVE = (
    "agy-bin", "chatgpt", "grok", "claude-bin", "cursor-bin", "opencode-go",
    "openrouter", "copilot",
)


def check(binary, root):
    env = {"LANG": "C", "TZ": "UTC"}
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "PATH"):
        directory = root / name.lower()
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    # Usage and its help must work without loading even explicitly selected config.
    config.write_text("provider: [\n", encoding="utf-8")
    env["TERM_LLM_CONFIG"] = str(config)
    # No inherited env (credentials, overrides, or proxy); route any accidental
    # proxy-aware HTTP to loopback without starting a server or using a real URL.
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        env[name] = env[name.upper()] = "http://127.0.0.1:1"

    usage_dir = Path(env["XDG_DATA_HOME"]) / "term-llm" / "usage"
    usage_dir.mkdir(parents=True)
    direct = dict(timestamp="2024-02-29T12:00:00Z", provider="fixture-provider",
                  model="fixture-direct", input_tokens=120, output_tokens=80,
                  cost_usd=0.125)
    external = dict(direct, model="fixture-external", cost_usd=0.375,
                    tracked_externally_by="fixture-tracker")
    later = dict(direct, timestamp="2024-03-01T00:00:00Z", cost_usd=2.0)
    (usage_dir / "fixture.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in (direct, external, later)),
        encoding="utf-8",
    )

    def run(*args):
        return subprocess.run(
            [binary, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", timeout=5,
        )

    def success(*args):
        result = run(*args)
        assert result.returncode == 0, (args, result)
        return result.stdout

    def failure(*args):
        result = run("usage", *args)
        assert result.returncode != 0, (args, result)
        assert not result.stdout.strip(), (args, "unexpected report or help", result)
        assert result.stderr.strip(), (args, "missing diagnostic", result)
        return result.stderr.lower()

    for args in (
        ("help", "usage"), ("usage", "-h"), ("usage", "--help=true"),
        ("usage", "--since=not-a-date", "-p", "chatgpt", "--help"),
    ):
        text = success(*args)
        for flag in ("--provider", "--since", "--until", "--json", "--breakdown",
                     "--include-external"):
            assert flag in text, (args, flag, text)
        assert "term-llm usage" in text.lower(), (args, text)
        assert "live" in text.lower(), (args, text)
        assert "offline" in text.lower() or "local" in text.lower(), (args, text)

    def report(options, cost, tokens):
        data = json.loads(success(*options))
        assert data["totals"]["totalCost"] == cost, (options, data)
        assert data["totals"]["totalTokens"] == tokens, (options, data)
        assert [day["date"] for day in data["daily"]] == ["2024-02-29"], data
        assert data["daily"][0]["breakdown"], data

    for selector in (LOCAL, ("--provider", "term-llm"), ("--provider=term-llm",),
                     ("-p=term-llm",), ("-pterm-llm",)):
        report(("usage", *selector, f"--since={DAY}", f"--until={DAY}", "--json"),
               0.125, 200)
    report(("--no-session", "usage", "--provider=all", *LOCAL,
            f"--since={NEXT_DAY}", "--since", DAY, f"--until={NEXT_DAY}", "--until", DAY,
            "--json=false", "--json=TRUE", "--include-external", "--include-external=0",
            "--breakdown", "--breakdown=false", "--help", "--help=false"), 0.125, 200)
    report(("usage", *LOCAL, *DATES, "--json", "--include-external=false",
            "--include-external=true"), 0.50, 400)

    text = success("usage", *LOCAL, *DATES, "--json", "--json=false")
    assert not text.lstrip().startswith("{"), text
    assert "fixture-direct" in text and "Total" in text, text

    for flag in ("--since", "--until"):
        for value in ("20230229", "20240431", "20241200", "20241301", "2024022",
                      "2024-02-29", "202402290", "2024x229"):
            diagnostic = failure(*LOCAL, "--json", flag, value)
            assert flag in diagnostic, (flag, value, diagnostic)
    for args in (
        ("--since", "--help"), ("--until", "-h"),
        ("--provider", "--help"), ("-p", "-h"),
        ("--json=maybe",), ("--include-external=",),
        ("--breakdown=maybe",), ("--help=maybe",),
        ("--unknown",), ("--model=fixture-direct",), ("--group-by=model",),
        ("--days=7",), ("--daily=false",), ("--copilot-model=fixture-direct",),
        ("--provider=term-llm:fixture-direct",),
    ):
        failure(*LOCAL, *DATES, *args)
    # As in Go, extra arguments are ignored.
    for extra in (("--", "--help"), ("--", "operand"), ("operand",), ("false",)):
        report(("usage", *LOCAL, *DATES, "--json", *extra), 0.125, 200)
    report(("usage", *LOCAL, *DATES, "--json", "--session-db=fixture.db"), 0.125, 200)
    assert not (root / "fixture.db").exists()
    for selector in ((), ("--provider=",), ("--provider=all",), ("-pclaude-code",)):
        diagnostic = failure(*selector, *DATES, "--json")
        assert "local" in diagnostic and "term-llm" in diagnostic, (selector, diagnostic)
    diagnostic = failure(*LOCAL, *DATES, "--json", "-pall")
    assert "local" in diagnostic and "term-llm" in diagnostic, diagnostic
    for provider in LIVE:
        diagnostic = failure("--provider", provider, "--json")
        assert "live" in diagnostic and ("usage" in diagnostic or "limit" in diagnostic), (
            provider, diagnostic,
        )
        unavailable = ("unavailable", "not available", "support", "not implemented", "disabled")
        assert any(word in diagnostic for word in unavailable), (provider, diagnostic)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="flags-") as tmp:
        check(Path(sys.argv[1]), Path(tmp))
    print("OK: usage flags, help, and offline-only provider selection")
