#!/usr/bin/env python3
"""A52: doctor accepts opaque MCP server names but rejects unknown policy fields."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


FIXTURE = """\
default_provider: ollama
mcp:
  servers:
    prod.db:
      agents: []
    Prod.DB:
      agents: [a52-fixture-only-agent]
"""
TYPO_VALUE = "a52-fixture-typo-value"
# A literal dotted key can match the warning check's flattened schema paths
# without being accepted by the strict MCP policy decoder.
CASES = (
    ("mcq", "mcq", 0),
    ("  server", "mcp.server", 1),
    ("      agent", "mcp.servers.Prod.DB.agent", 1),
    ('  "servers.prod.agents"', None, 1),
    ('      "agents.extra"', "mcp.servers.Prod.DB.agents.extra", 1),
)


def check_mcp(exe):
    with tempfile.TemporaryDirectory(prefix="a52-mcp-") as tmp:
        root = Path(tmp).resolve()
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

        def run(source, expected_status):
            config.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            for value in ("a52-fixture-only-agent", TYPO_VALUE):
                assert value not in result.stdout and value not in result.stderr, "scalar leaked"
            assert config.read_text(encoding="utf-8") == source, "doctor changed config"
            assert result.returncode == expected_status, (result.returncode, result.stdout, result.stderr)
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], report
            return report["findings"]

        assert run(FIXTURE, 0) == [], "dotted MCP names and agents should be accepted"
        line = len(FIXTURE.splitlines()) + 1
        for key, warning_path, status in CASES:
            findings = run(FIXTURE + f"{key}: [{TYPO_VALUE}]\n", status)
            assert len(findings) == (warning_path is not None) + status, (key, findings)
            assert all(finding["check"] == "config" for finding in findings), (key, findings)
            if warning_path is not None:
                warning, = [finding for finding in findings if finding["severity"] == "warn"]
                assert warning["title"] == f'unknown config key "{warning_path}"', warning
                assert warning["detail"].splitlines()[0] == f"line {line}: term-llm ignores this key entirely", warning
                assert warning["fixable"] is True, warning
            if status == 1:
                error, = [finding for finding in findings if finding["severity"] == "error"]
                assert error["title"] == "config failed validation", error
                assert error["fixable"] is False, error


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_mcp.py /absolute/path/to/term-llm")
    check_mcp(Path(sys.argv[1]))
    print("OK: opaque MCP server names accepted; strict unknown fields rejected without value leaks")
