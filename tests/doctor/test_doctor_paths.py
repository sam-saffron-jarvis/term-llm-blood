#!/usr/bin/env python3
"""A52: doctor follows the existing config path precedence."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def paths(exe):
    with tempfile.TemporaryDirectory(prefix="a52-paths-", dir="/tmp") as tmp:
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

        def fixture(path, marker):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(f"default_provider: ollama\n{marker}: synthetic\n", encoding="utf-8")
            return path

        detached = fixture(root / "detached config.yaml", "fixture_detached_path")
        attached = fixture(root / "attached config.yaml", "fixture_attached_path")
        override = fixture(root / "environment.yaml", "fixture_environment_path")
        xdg_config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        fixture(xdg_config, "fixture_xdg_yaml_path")
        fixture(xdg_config.with_suffix(".yml"), "fixture_xdg_yml_path")
        fixture(Path(env["HOME"]) / ".config" / "term-llm" / "config.yaml", "fixture_home_path")

        def check(marker, child_env, *root_flags):
            result = subprocess.run(
                [str(exe), *root_flags, "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=child_env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert result.returncode == 0, (marker, result.returncode, result.stdout, result.stderr)
            findings = json.loads(result.stdout)["findings"]
            assert [(f["title"], f["severity"]) for f in findings] == [
                (f'unknown config key "{marker}"', "warn"),
            ], (marker, findings)

        override_env = dict(env, TERM_LLM_CONFIG=str(override))
        check("fixture_detached_path", override_env, "--config", str(detached))
        check("fixture_attached_path", override_env, f"--config={attached}")
        check("fixture_environment_path", override_env)
        check("fixture_xdg_yaml_path", env)
        xdg_config.unlink()
        check("fixture_xdg_yml_path", env)
        check("fixture_home_path", {k: v for k, v in env.items() if k != "XDG_CONFIG_HOME"})
        check("fixture_home_path", dict(env, XDG_CONFIG_HOME=""))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_paths.py /absolute/path/to/term-llm")
    paths(Path(sys.argv[1]))
    print("OK: --config, TERM_LLM_CONFIG, XDG .yaml/.yml, and HOME precedence")
