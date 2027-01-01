#!/usr/bin/env python3
"""A52: compare the legacy provider key's ordered diagnostics with offline Go."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


CONTROL = "default_provider: ollama\n"
SENTINEL = "A52_ALIAS_SCALAR_SENTINEL"
LEGACY = f"# Synthetic offline fixture\nprovider: ollama\ndefalt_provider: {SENTINEL}\n"
SKIPPED = ["db", "credentials", "mcp", "stale", "binaries"]
EXPECTED = [
    ('unknown config key "provider"', "warn", True, "line 2:"),
    ('unknown config key "defalt_provider"', "warn", True, "line 3:"),
    ('deprecated config key "provider"', "info", False, "line 2:"),
]


def run(exe, fixture, root, env, config):
    config.write_text(fixture, encoding="utf-8")
    result = subprocess.run(
        [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
        encoding="utf-8", timeout=5,
    )
    assert result.returncode == 0, result
    assert SENTINEL not in result.stdout and SENTINEL not in result.stderr, result
    assert config.read_text(encoding="utf-8") == fixture, "doctor changed the fixture"
    report = json.loads(result.stdout)
    assert set(report) == {"findings", "ran", "skipped"}, report
    assert report["ran"] == ["config"] and report["skipped"] == SKIPPED, report
    return report["findings"]


def key_findings(findings):
    # Go can check the fallback provider's credentials; Blood's port is key-only.
    return [f for f in findings if f["title"] != 'provider "openrouter" has no usable credential']


def check_order(findings):
    summary = [
        (f["title"], f["severity"], f["fixable"], f["detail"].partition(":")[0] + ":")
        for f in findings
    ]
    assert summary == EXPECTED, findings
    assert all(f["check"] == "config" for f in findings), findings


def check(exe, go):
    with tempfile.TemporaryDirectory(prefix="a52-aliascli-", dir="/tmp") as tmp:
        root = Path(tmp)
        home, xdg = root / "home", root / "xdg"
        home.mkdir(mode=0o700)
        config = xdg / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700, parents=True)
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        assert run(go, CONTROL, root, env, config) == []
        assert run(exe, CONTROL, root, env, config) == []
        reference = key_findings(run(go, LEGACY, root, env, config))
        actual = run(exe, LEGACY, root, env, config)
        check_order(reference)
        check_order(actual)
        for observed, expected in zip(actual, reference):
            if expected["severity"] == "warn":
                remedy = observed["remedy"]
                assert "--fix" in remedy and "go" in remedy.lower().split(), observed
                assert observed == {**expected, "remedy": remedy}, (observed, expected)
            else:
                assert observed == expected, (observed, expected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_aliascli.py /absolute/path/to/term-llm")
    go = Path(__file__).resolve().parents[3] / "term-llm"
    check(Path(sys.argv[1]), go)
    print("OK: Go parity for ordered unknown warnings and deprecated provider info")
