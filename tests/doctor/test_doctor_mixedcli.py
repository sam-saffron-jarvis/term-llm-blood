#!/usr/bin/env python3
"""A52: doctor separates literal MCP validation from dotted key warnings."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


BASE = "default_provider: ollama\n"
ERROR = ("config", "error", "config failed validation", None)


def unknown(key, line):
    return ("config", "warn", f'unknown config key "{key}"', line)


CASES = (
    ("uppercase-root-typo", "MCP: {servers: {fixture: {agent: []}}}\n",
     1, [unknown("MCP", 2), ERROR]),
    ("uppercase-root-corrected", "MCP: {servers: {fixture: {agents: []}}}\n",
     0, [unknown("MCP", 2)]),
    ("case-variant-empty-roots", "mcp: {}\nMCP: {}\n",
     1, [unknown("MCP", 3), ERROR]),
    ("literal-dotted-parent", 'mcp: {"servers.fixture": {agent: []}}\n',
     1, [unknown("mcp.servers.fixture.agent", 2), ERROR]),
    ("nested-corrected", "mcp: {servers: {fixture: {agents: []}}}\n", 0, []),
    ("single-empty-root", "mcp: {}\n", 0, []),
)


def check(exe, source, expected_status, expected_findings):
    with tempfile.TemporaryDirectory(prefix="a52-mixedcli-", dir="/tmp") as tmp:
        root = Path(tmp)
        env = {
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / var.lower()
            directory.mkdir(mode=0o700)
            env[var] = str(directory)

        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        data = (BASE + source).encode("utf-8")
        config.touch(mode=0o600)
        config.write_bytes(data)
        result = subprocess.run(
            [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
            cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=5,
        )
        assert config.read_bytes() == data, "doctor changed the configuration"
        report = json.loads(result.stdout)
        assert report["ran"] == ["config"], report["ran"]

        findings = []
        for finding in report["findings"]:
            title = finding["title"]
            if title.startswith('provider "'):
                continue  # Provider messages are outside the scope of this fixture.
            line = None
            if title.startswith("unknown config key "):
                match = re.match(r"line ([1-9][0-9]*):", finding.get("detail", ""))
                assert match, f"missing source line for {title}"
                line = int(match[1])
            findings.append((finding["check"], finding["severity"], title, line))
        assert (result.returncode, findings) == (expected_status, expected_findings), (
            "expected", expected_status, expected_findings, "got", result.returncode, findings,
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_mixedcli.py /absolute/path/to/term-llm")
    failures = []
    for name, source, status, findings in CASES:
        try:
            check(Path(sys.argv[1]), source, status, findings)
        except (AssertionError, ValueError) as err:
            failures.append(f"{name}: {err}")
    if failures:
        raise SystemExit(f"FAIL: {len(failures)}/{len(CASES)} mixed MCP CLI cases\n" + "\n".join(failures))
    print(f"OK: {len(CASES)} mixed MCP CLI cases matched expected exits and ordered findings")
