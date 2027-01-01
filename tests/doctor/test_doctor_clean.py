#!/usr/bin/env python3
"""A52: the config-only doctor accepts ordinary root and nested settings."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


# Keys come from refs/internal/config/schema.go. Ollama avoids unrelated Go
# credential findings; this check does not contact a local daemon.
FIXTURE = """\
# Synthetic offline config; nothing here is needed from the host.
default_provider: ollama
provider_discovery: config
providers:
  ollama: {}
auto_compact: false
prompt_cache_keepalive:
  enabled: true
  interval: 5m
  max_requests: 2
chat:
  provider: ollama
  model: fixture-chat
  instructions: fixture chat instructions
  max_turns: 20
  terminal_title: smart
  terminal_title_format: fixture title
  terminal_progress: true
ask:
  provider: ollama
  model: fixture-ask
  instructions: fixture ask instructions
  max_turns: 10
  stdin_inline_max_bytes: 1024
  stdin_max_bytes: 8192
exec:
  provider: ollama
  model: fixture-exec
  suggestions: 4
  instructions: fixture exec instructions
sessions:
  enabled: false
  max_age_days: 7
  max_count: 10
  path: fixture-sessions.db
  strip_image_base64: true
web:
  default_agent: developer
  project_default_agent: developer
  agent_picker:
    common: [developer, sysadmin]
file_tracking:
  enabled: false
  max_file_bytes: 1024
  max_session_bytes: 4096
  max_total_bytes: 8192
  max_observation_rows: 100
  max_observation_session_rows: 20
  max_observation_bytes: 2048
  max_observation_session_bytes: 1024
  max_observation_age_days: 7
  path: fixture-tracking
"""


def check_clean(exe):
    with tempfile.TemporaryDirectory(prefix="a52-clean-") as tmp:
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
        source = FIXTURE.encode("utf-8")
        config.write_bytes(source)
        config.chmod(0o600)

        args = [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"]
        result = subprocess.run(
            args, cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=5,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert json.loads(result.stdout) == {
            "findings": [],
            "ran": ["config"],
            "skipped": ["db", "credentials", "mcp", "stale", "binaries"],
        }, result.stdout
        assert config.read_bytes() == source, "read-only doctor modified the config"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_clean.py /absolute/path/to/term-llm")
    check_clean(Path(sys.argv[1]))
    print("OK: valid root and nested config settings have no doctor findings")
