#!/usr/bin/env python3
"""A52: exercise read-only doctor configuration diagnostics through the CLI."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


TYPO = b"""\
# Synthetic offline configuration.
deafult_provider: ollama
providers:
  ollama:
    modle: a52-fixture-model
"""
CORRECTED = TYPO.replace(b"deafult_provider", b"default_provider").replace(b"modle", b"model")
INVALID = b"default_provider: ollama\nproviders: [\n"


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a52-journey-", dir="/tmp") as tmp:
        def check(case, source, expected_status, *scope):
            root = Path(tmp) / case
            root.mkdir(mode=0o700)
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
            if source is not None:
                config.write_bytes(source)
                config.chmod(0o600)

            result = subprocess.run(
                [str(exe), "doctor", *scope, "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert result.returncode == expected_status, (
                case, "doctor exit status", expected_status, result.returncode,
                result.stdout, result.stderr,
            )
            try:
                report = json.loads(result.stdout)
            except ValueError as err:
                raise AssertionError((case, "expected a JSON report", result.stdout, result.stderr)) from err
            assert report["ran"] == ["config"], report
            assert report["skipped"] == ["db", "credentials", "mcp", "stale", "binaries"], report
            if source is None:
                assert not config.exists(), "doctor created the missing configuration"
            else:
                assert config.read_bytes() == source, (case, "doctor modified the configuration")
            return report["findings"], config

        findings, _ = check("typos", TYPO, 0, "--only", "config")
        # Go also checks configured providers; only key diagnostics are in A52 scope.
        keys = [f for f in findings if f["title"].startswith("unknown config key ")]
        actual = [(f["check"], f["title"], f["severity"], f["detail"], f["fixable"]) for f in keys]
        expected = [
            ("config", 'unknown config key "deafult_provider"', "warn",
             'line 2: term-llm ignores this key entirely\ndid you mean "default_provider"?', True),
            ("config", 'unknown config key "providers.ollama.modle"', "warn",
             'line 5: term-llm ignores this key entirely\ndid you mean "providers.ollama.model"?', True),
        ]
        assert actual == expected, (actual, expected)

        clean, _ = check("corrected", CORRECTED, 0, "--only=config")
        assert clean == [], clean

        missing, config = check("missing", None, 0, "--only", "config")
        assert len(missing) == 1, missing
        assert (missing[0]["check"], missing[0]["title"], missing[0]["severity"]) == (
            "config", "no config file", "info",
        ), missing
        assert missing[0]["detail"] == f"{config} does not exist; built-in defaults are in use", missing

        invalid, _ = check("invalid", INVALID, 1, "--only", "config")
        assert len(invalid) == 1, invalid
        assert (invalid[0]["check"], invalid[0]["title"], invalid[0]["severity"]) == (
            "config", "config file is not valid YAML", "error",
        ), invalid


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_journey.py /absolute/path/to/term-llm")
    journey(Path(sys.argv[1]))
    print("OK: doctor reported both config typos, clean corrections, missing config and invalid YAML without edits")
