#!/usr/bin/env python3
"""A52: offline doctor accepts custom provider maps and reports only key typos."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


PROVIDER = "fixture-engine"
CONTROL = f"""\
# Synthetic configuration; no service is contacted.
default_provider: ollama
providers:
  {PROVIDER}:
    type: openai_compatible
    model: 'a52-model-value'
    fast_model: 'a52-fast-model-value'
    env:
      A52_CUSTOM_ENV: 'a52-env-value'
    headers:
      'X-A52-Trace-Token': 'a52-header-value'
    model_map:
      'fixture.alias-v2': 'a52-map-value'
"""
TYPO = CONTROL.replace("    fast_model:", "    fast_modell:")
TYPO_LINE = next(i for i, line in enumerate(TYPO.splitlines(), 1)
                 if line.startswith("    fast_modell:"))
TITLE = f'unknown config key "providers.{PROVIDER}.fast_modell"'
DETAIL = (f"line {TYPO_LINE}: term-llm ignores this key entirely\n"
          f'did you mean "providers.{PROVIDER}.fast_model"?')
SCALARS = ("ollama", "openai_compatible", "a52-model-value", "a52-fast-model-value",
           "a52-env-value", "a52-header-value", "a52-map-value")


def check_provider(exe):
    with tempfile.TemporaryDirectory(prefix="a52-provider-", dir="/tmp") as tmp:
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
        config.touch(mode=0o600, exist_ok=False)

        def run(*flags):
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", *flags],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=5,
            )
            for value in SCALARS:
                assert value not in result.stdout and value not in result.stderr, (
                    flags, "doctor disclosed a YAML scalar",
                )
            assert result.returncode == 0, (flags, result.returncode, result.stdout, result.stderr)
            return result.stdout

        config.write_text(CONTROL, encoding="utf-8")
        assert json.loads(run("--json"))["findings"] == [], "valid custom provider keys were flagged"

        config.write_text(TYPO, encoding="utf-8")
        findings = json.loads(run("--json"))["findings"]
        assert len(findings) == 1, findings
        finding = findings[0]
        assert finding["check"] == "config", finding
        assert finding["title"] == TITLE, finding
        assert finding["severity"] == "warn", finding
        assert finding["detail"] == DETAIL, finding
        assert finding["fixable"] is True, finding
        assert "--fix" in finding["remedy"] and "go" in finding["remedy"].lower(), finding

        human = run()
        assert TITLE in human, human
        assert all(line in human for line in DETAIL.splitlines()), human
        assert config.read_text(encoding="utf-8") == TYPO, "doctor changed the config"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_provider.py /absolute/path/to/term-llm")
    check_provider(Path(sys.argv[1]))
    print("OK: custom provider keys accepted; typo reported without scalar disclosure")
