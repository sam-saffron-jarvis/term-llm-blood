#!/usr/bin/env python3
"""No `agents` command may cost the user the comments in config.yaml.

Go edits the file in place. Until Blood can, its editing commands must be
refused and leave the file byte for byte as it was."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile

CONFIG = """# my header comment
default_provider: ollama # trailing
providers:
  ollama:
    type: openai_compatible
    model: "quoted model"
    base_url: http://127.0.0.1:9/v1
# before agents
agents:
  preferences:
    developer:
      model: old # keep me
"""
COMMENTS = ("# my header comment", "# trailing", "# before agents", "# keep me")


def main():
    binary = os.path.abspath(sys.argv[1])
    with tempfile.TemporaryDirectory() as home:
        config = Path(home, "config", "term-llm", "config.yaml")
        config.parent.mkdir(parents=True)
        env = {"HOME": home, "PATH": os.environ["PATH"], "EDITOR": "false",
               "XDG_CONFIG_HOME": f"{home}/config", "XDG_DATA_HOME": f"{home}/data"}
        for args in (["set", "developer", "max_turns=5"], ["clear", "developer", "model"]):
            config.write_text(CONFIG)
            result = subprocess.run([binary, "agents", *args], env=env, cwd=home, text=True,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            after = config.read_text()
            if result.returncode:
                assert after == CONFIG, (args, after)
                continue
            lost = [c for c in COMMENTS if c not in after and not (args[0] == "clear" and c == "# keep me")]
            assert not lost, (args, "lost comments", lost)


if __name__ == "__main__":
    main()
