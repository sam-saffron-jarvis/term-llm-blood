#!/usr/bin/env python3
"""A52: pin Go's config-key edit distance and tie rules through the CLI."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


FIXTURE = """\
default_provider: ollama
agents:
  preferences:
    fixture-agent:
      tools_sabled: fixture
      mxx: fixture
      xxx: fixture
xxxxxlt_provider: fixture
xxxxxxt_provider: fixture
unrelated_zzqqwwvvyynnbb: fixture
"""
PREF = "agents.preferences.fixture-agent."
CASES = (
    # Both tools_disabled and tools_enabled have distance 2; Go sorts the tie.
    (5, PREF + "tools_sabled", PREF + "tools_disabled"),
    # Agent preferences use the field alone to calculate the threshold (floor 2).
    (6, PREF + "mxx", PREF + "mcp"),
    (7, PREF + "xxx", None),
    # The 16-byte static keys are at distance 5 and 6, respectively.
    (8, "xxxxxlt_provider", "default_provider"),
    (9, "xxxxxxt_provider", None),
    (10, "unrelated_zzqqwwvvyynnbb", None),
)


def check(exe):
    with tempfile.TemporaryDirectory(prefix="a52-distance-", dir="/tmp") as tmp:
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
        config.write_text(FIXTURE, encoding="utf-8")
        config.chmod(0o600)

        result = subprocess.run(
            [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=5,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        # Go's unrelated provider diagnostics and repair text are outside A52.
        findings = [f for f in json.loads(result.stdout)["findings"]
                    if f["title"].startswith("unknown config key ")]
        assert len(findings) == len(CASES), findings
        for finding, (line, key, suggestion) in zip(findings, CASES):
            detail = f"line {line}: term-llm ignores this key entirely"
            if suggestion is not None:
                detail += f'\ndid you mean "{suggestion}"?'
            assert finding["title"] == f'unknown config key "{key}"', finding
            assert finding["detail"] == detail, (key, finding["detail"], detail)
            assert finding["severity"] == "warn" and finding["fixable"] is True, finding


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_distancecli.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: Go-compatible lexical tie, inclusive distance limits, and no distant suggestion")
