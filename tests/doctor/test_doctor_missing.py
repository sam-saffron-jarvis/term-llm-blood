#!/usr/bin/env python3
"""A52: missing/default config, clean documents, and doctor exit summaries."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


SKIPPED = ["db", "credentials", "mcp", "stale", "binaries"]
DOCTOR_ERROR = "Error: doctor found problems that need attention\n"


def check(exe):
    with tempfile.TemporaryDirectory(prefix="a52-missing-", dir="/tmp") as tmp:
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

        def run(*args, code=0):
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert result.returncode == code, (args, result.returncode, result.stdout, result.stderr)
            assert result.stderr == (DOCTOR_ERROR if code else ""), result.stderr
            return result.stdout

        def report(findings):
            return {"findings": findings, "ran": ["config"], "skipped": SKIPPED}

        assert not config.parent.exists()
        before = set(root.rglob("*"))
        missing = json.loads(run("--json"))
        assert missing == report([{
            "check": "config",
            "title": "no config file",
            "severity": "info",
            "detail": f"{config} does not exist; built-in defaults are in use",
            "fixable": False,
        }]), missing
        assert set(root.rglob("*")) == before, "doctor created files or directories for missing config"
        missing_human = run()
        assert missing_human.endswith("Nothing to report. 1 info\n"), missing_human
        assert set(root.rglob("*")) == before, "human doctor created files or directories"

        config.parent.mkdir(mode=0o700)
        for source in ("", "  \n\n", "# Comment only\n  # Another comment\n", "{}\n"):
            config.write_text(source, encoding="utf-8")
            clean = json.loads(run("--json"))
            assert clean == report([]), (source, clean)
            clean_human = run()
            assert clean_human.endswith("Nothing to report. no findings\n"), clean_human
            assert config.read_text(encoding="utf-8") == source

        source = "provider: ollama\nunknown_fixture_one: true\nunknown_fixture_two: false\n"
        config.write_text(source, encoding="utf-8")
        warnings = json.loads(run("--json"))
        assert warnings == report(warnings["findings"]), warnings
        assert [(finding["severity"], finding["title"]) for finding in warnings["findings"]] == [
            ("warn", 'unknown config key "provider"'),
            ("warn", 'unknown config key "unknown_fixture_one"'),
            ("warn", 'unknown config key "unknown_fixture_two"'),
            ("info", 'deprecated config key "provider"'),
        ], warnings
        warnings_human = run()
        assert "3 warn, 1 info" in warnings_human.splitlines(), warnings_human
        assert config.read_text(encoding="utf-8") == source

        source = "default_provider: [ollama\n"
        config.write_text(source, encoding="utf-8")
        error = json.loads(run("--json", code=1))
        assert error == report(error["findings"]), error
        assert [finding["severity"] for finding in error["findings"]] == ["error"], error
        error_human = run(code=1)
        assert error_human.endswith("\n1 error\n"), error_human
        assert config.read_text(encoding="utf-8") == source


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_missing.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: missing config stays absent; clean, warn, and error reports have expected counts and exits")
