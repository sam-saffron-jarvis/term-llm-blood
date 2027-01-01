#!/usr/bin/env python3
"""A52: report only outermost unknown keys, in YAML source order."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


FIXTURE = """\
default_provider: ollama
sessions:
  enabled: false
  unmatched_session_group:
    suppressed_child:
      suppressed_grandchild: fixture
exec: {unmatched_exec_option: fixture, suggestions: 4}
"""


def check(exe):
    with tempfile.TemporaryDirectory(prefix="a52-outer-") as tmp:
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
        config.write_text(FIXTURE, encoding="utf-8")

        result = subprocess.run(
            [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=5,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        findings = json.loads(result.stdout)["findings"]
        assert [f["title"] for f in findings] == [
            'unknown config key "sessions.unmatched_session_group"',
            'unknown config key "exec.unmatched_exec_option"',
        ], findings
        for finding, line in zip(findings, (4, 7)):
            assert finding["severity"] == "warn", finding
            assert finding["detail"] == f"line {line}: term-llm ignores this key entirely", finding
            assert finding["fixable"] is True, finding


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_outer.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: only outermost unknown keys reported, in block/flow source order")
