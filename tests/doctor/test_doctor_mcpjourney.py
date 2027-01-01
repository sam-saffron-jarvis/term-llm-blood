#!/usr/bin/env python3
"""A52: doctor warns and fails validation on a strict MCP policy typo."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


TYPO = b"""\
default_provider: ollama
mcp:
  servers:
    synthetic.docs:
      agent: [writer]
"""
CORRECTED = TYPO.replace(b"agent:", b"agents:")


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a52-mcpjourney-", dir="/tmp") as tmp:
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
        config.touch(mode=0o600)

        def run(source):
            config.write_bytes(source)
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert config.read_bytes() == source, "doctor modified the configuration"
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], report
            # Provider authentication is outside the scope of this fixture.
            findings = [f for f in report["findings"] if not (
                f["title"].startswith('provider "') and f["title"].endswith("has no usable credential")
            )]
            summary = [(f["check"], f["severity"], f["title"]) for f in findings]
            return result, summary

        typo, typo_findings = run(TYPO)
        corrected, corrected_findings = run(CORRECTED)
        assert (corrected.returncode, corrected_findings) == (0, []), corrected
        assert (typo.returncode, typo_findings) == (1, [
            ("config", "warn", 'unknown config key "mcp.servers.synthetic.docs.agent"'),
            ("config", "error", "config failed validation"),
        ]), typo


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_mcpjourney.py /absolute/path/to/term-llm")
    journey(Path(sys.argv[1]))
    print("OK: doctor warns, then rejects the strict MCP typo; corrected configuration passes")
