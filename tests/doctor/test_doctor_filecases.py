#!/usr/bin/env python3
"""A52: doctor rejects unsafe config file inputs without reading or modifying them."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


LIMIT = 1024 * 1024
SCALAR = b"a52-synthetic-private-scalar"
CONFIG = b"default_provider: ollama\neditor: " + SCALAR + b"\n"


def file_state(path):
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns)


def run_cases(exe):
    with tempfile.TemporaryDirectory(prefix="a52-filecases-") as tmp:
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

        def rejects(path):
            argv = [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"]
            try:
                result = subprocess.run(
                    argv, cwd=root, env={**env, "TERM_LLM_CONFIG": str(path)},
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
                )
            except subprocess.TimeoutExpired as exc:
                raise AssertionError(f"doctor hung on {path.name}") from exc
            assert SCALAR not in result.stdout + result.stderr, path.name
            assert result.returncode == 1, (path.name, result)
            assert result.stderr == b"Error: doctor found problems that need attention\n", result
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], report
            assert report["skipped"] == ["db", "credentials", "mcp", "stale", "binaries"], report
            findings = report["findings"]
            assert len(findings) == 1, report
            finding = findings[0]
            assert finding["severity"] == "error", finding
            assert isinstance(finding["title"], str) and finding["title"], finding
            assert not finding.get("fixable", False), finding

        target = root / "target.yaml"
        target.write_bytes(CONFIG)
        target.chmod(0o600)
        # An old atime makes an accidental read observable even under relatime.
        os.utime(target, (1, 2))
        link = root / "symlink.yaml"
        link.symlink_to(target.name)
        before = file_state(target)
        rejects(link)
        assert file_state(target) == before, "symlink target was touched"
        assert link.is_symlink() and os.readlink(link) == target.name, "symlink was changed"

        directory = root / "directory.yaml"
        directory.mkdir(mode=0o700)
        fifo = root / "fifo.yaml"
        # No writer: a blocking open here must fail the timeout rather than hang the test.
        os.mkfifo(fifo, mode=0o600)
        for path in (directory, fifo):
            before = file_state(path)
            rejects(path)
            assert file_state(path) == before, f"{path.name} was touched"

        oversized = root / "oversized.yaml"
        # Truncating this valid YAML at the cap would still leave valid YAML.
        oversized.write_bytes(CONFIG + b"#" + b"x" * (LIMIT - len(CONFIG)))
        oversized.chmod(0o600)
        os.utime(oversized, (1, 2))
        before = file_state(oversized)
        assert oversized.stat().st_size == LIMIT + 1
        rejects(oversized)
        assert file_state(oversized) == before, "oversized file was touched"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_filecases.py /absolute/path/to/term-llm")
    run_cases(Path(sys.argv[1]))
    print("OK: symlink, directory, FIFO and oversized config rejected without touching targets")
