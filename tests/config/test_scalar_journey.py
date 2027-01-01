#!/usr/bin/env python3
"""A51: change exec suggestions through the public CLI, then reopen the config."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


PROVIDER = "a51-custom"
MODEL = "fixture-chat-model"
KEY = "exec.suggestions"
FIXTURE = f"""\
# Synthetic configuration for an offline journey.
provider_discovery: config
default_provider: {PROVIDER} # Keep the default provider.
providers:
  {PROVIDER}:
    type: openai_compatible
    base_url: http://127.0.0.1:1/v1
    model: {MODEL}
exec:
  # Retain this comment above the edited setting.
  suggestions: 4 # Keep this inline suggestion note.
sessions:
  enabled: false # Keep sessions disabled.
"""


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a51-config-") as tmp:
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
        with config.open("x", encoding="utf-8") as stream:
            config.chmod(0o600)
            stream.write(FIXTURE)

        def run(*args):
            result = subprocess.run(
                [str(exe), *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
            return result.stdout

        assert run("config", "get", KEY) == "4\n", "expected stored suggestions before editing"
        assert run("config", "path") == f"{config}\n", "wrong config path"
        assert run("config", "set", KEY, "5") == f"{KEY} = 5\n", "wrong write confirmation"
        assert run("config", "get", KEY) == "5\n", "edit not visible in a new process"
        assert run("config", "get", "sessions.enabled") == "false\n", "sessions changed"

        default = run("config", "get", "default_provider")
        assert default == f"{PROVIDER}\n", "default provider changed"
        assert run("config", "get", f"providers.{PROVIDER}.model") == f"{MODEL}\n"
        # Provider detail resolves the saved selection without contacting its endpoint.
        provider = json.loads(run("providers", default.removesuffix("\n"), "--json"))
        assert provider["name"] == PROVIDER and provider["type"] == "openai_compatible", provider
        assert provider["configured"] is True and MODEL in provider["models"], provider

        source = config.read_text(encoding="utf-8")
        for line in FIXTURE.splitlines():
            if "#" in line:
                comment = line[line.index("#"):]
                assert comment in source, ("lost config comment", comment)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_scalar_journey.py /absolute/path/to/term-llm")
    journey(Path(sys.argv[1]))
    print("OK: suggestions 4 -> 5; provider, sessions and comments retained")
