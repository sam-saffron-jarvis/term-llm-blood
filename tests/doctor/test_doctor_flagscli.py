#!/usr/bin/env python3
"""Scoped doctor flags, sanitized usage failures, and read-only CLI behavior."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


VALUE = "flags-private-scalar"
INPUT = "flags-private-operand"
REPORT = {
    "findings": [],
    "ran": ["config"],
    "skipped": ["db", "credentials", "mcp", "stale", "binaries"],
}


def check(exe):
    with tempfile.TemporaryDirectory(prefix="flags-") as scratch:
        root = Path(scratch)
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

        config = root / "config.yaml"
        config.write_text(f"default_provider: ollama\nask: {{model: {VALUE}}}\n", encoding="utf-8")
        malformed = root / "malformed.yaml"
        malformed.write_text(f"default_provider: [{VALUE}\n", encoding="utf-8")
        for path in (config, malformed):
            path.chmod(0o600)

        def snapshot(path):
            info = path.stat()
            return path.read_bytes(), info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns

        before = {path: snapshot(path) for path in (config, malformed)}

        def cli(*args, path=config):
            result = subprocess.run(
                [str(exe), "doctor", *args], cwd=root, stdin=subprocess.DEVNULL,
                env={**env, "TERM_LLM_CONFIG": str(path)}, capture_output=True,
                encoding="utf-8", timeout=5,
            )
            assert VALUE not in result.stdout + result.stderr, result
            return result

        for flag in ("--help", "-h"):
            result = cli(flag, path=malformed)
            assert result.returncode == 0 and result.stderr == "", result
            for term in ("doctor", "--only", "config", "--json", "--skip-deferred"):
                assert term in result.stdout, (term, result)

        for args in (
            ("--only", "config", "--skip-deferred", "--json"),
            ("--json", "--only=config"),
            ("--verbose", "--skip-deferred", "--json", "--only", "config"),
            ("--only=config", "-v", "--json", "--skip-deferred"),
            ("--only=config", "--json", "--skip-deferred=false"),
        ):
            result = cli(*args)
            assert result.returncode == 0 and result.stderr == "", result
            assert json.loads(result.stdout) == REPORT, result

        result = cli("--only=config")
        assert result.returncode == 0 and result.stdout.strip() and result.stderr == "", result

        def rejected(args, *private):
            result = cli(*args)
            assert result.returncode > 0 and result.stdout == "" and result.stderr.strip(), result
            for text in (INPUT, *private):
                assert text not in result.stderr, result

        for args in ((), ("--json",), ("--only",), ("--only=",)):
            rejected(args)
        for scope in (INPUT, "db", "config,mcp", f"config,{INPUT}"):
            rejected(("--json", "--only", scope))
            rejected(("--json", f"--only={scope}"))
        for extra in ("--fix", "--yes", "-y", f"--unsupported={INPUT}"):
            rejected(("--json", "--only=config", extra), INPUT)
        # As in Go, an extra argument is ignored.
        result = cli("--json", "--only=config", INPUT)
        assert result.returncode == 0 and json.loads(result.stdout) == REPORT and INPUT not in result.stderr, result
        rejected(("--only=config", "--only", "mcp"))

        for path, expected in before.items():
            assert snapshot(path) == expected, ("doctor changed config", path.name)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_flagscli.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: doctor help, scoped flag order, sanitized rejection, and unchanged config")
