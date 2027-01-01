#!/usr/bin/env python3
"""A52: doctor recognizes preferences for arbitrary agent names."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


AGENT = "a52-probe-agent-27"
CORRECT = "spawn_max_swarm_parallel"
TYPO = "spawn_max_swarm_paralel"
FIXTURE = f"""\
default_provider: ollama
agents:
  preferences:
    a52-other-agent:
      provider: ollama
      model: a52-fixture-model
      tools_enabled: [read_file]
      tools_disabled: [shell]
      mcp: []
      shell_allow: []
      shell_auto_run: false
      spawn_max_parallel: 2
      spawn_max_depth: 1
      spawn_timeout: 30
      spawn_allowed_agents: []
      allowed_models: [ollama:a52-fixture-model]
      max_turns: 5
      search: false
    {AGENT}:
      {CORRECT}: 7
      max_turns: 3
"""


def check(exe):
    with tempfile.TemporaryDirectory(prefix="a52-agentprefs-", dir="/tmp") as tmp:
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

        def findings(source):
            config.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
            assert "a52-fixture-model" not in result.stdout + result.stderr, "scalar value leaked"
            assert config.read_bytes() == source.encode("utf-8"), "doctor edited the config"
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], report
            return report["findings"]

        clean = findings(FIXTURE)
        assert clean == [], clean

        misspelled = findings(FIXTURE.replace(CORRECT, TYPO))
        assert len(misspelled) == 1, misspelled
        finding = misspelled[0]
        prefix = f"agents.preferences.{AGENT}."
        assert finding["check"] == "config", finding
        assert finding["title"] == f'unknown config key "{prefix}{TYPO}"', finding
        assert finding["severity"] == "warn" and finding["fixable"] is True, finding
        assert finding["detail"] == (
            'line 20: term-llm ignores this key entirely\n'
            f'did you mean "{prefix}{CORRECT}"?'
        ), finding


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_agentprefs.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: arbitrary agent preferences accepted; typo suggestion retains the agent name")
