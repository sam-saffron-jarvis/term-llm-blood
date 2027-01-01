#!/usr/bin/env python3
"""Run: python3 -B tests/config/test_scalar_files.py /absolute/path/to/term-llm."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


OLD_VALUE = b"a51-old-file-marker"
NEW_VALUE = "a51-new-file-marker"
CONFIG = b"ask:\n  model: " + OLD_VALUE + b"\n"


def snapshot(directory):
    """Record entries without following links or opening special files."""
    entries = {}
    for path in sorted(directory.iterdir()):
        info = path.lstat()
        metadata = (info.st_mode, info.st_dev, info.st_ino, info.st_nlink, info.st_uid, info.st_gid)
        if stat.S_ISDIR(info.st_mode):
            entries[path.name] = (metadata, snapshot(path))
            continue
        if stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            content = path.read_bytes()
        else:
            content = None
        # Omit atime: the fixture itself reads regular files and symlinks.
        entries[path.name] = (metadata, info.st_mtime_ns, info.st_ctime_ns, content)
    return entries


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a51-files-", dir="/tmp") as directory:
        root = Path(directory)
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TERM_LLM_SKIP_UPDATE_CHECK": "1", "TERM_LLM_OFFLINE": "1"}
        for variable in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "TMPDIR"):
            path = root / variable.lower()
            path.mkdir(mode=0o700)
            env[variable] = str(path)
        fixtures = root / "fixtures"
        fixtures.mkdir(mode=0o700)

        def regular(name, mode=0o600):
            path = fixtures / name
            path.write_bytes(CONFIG)
            path.chmod(mode)
            return path

        def run(path, verb, *value):
            try:
                return subprocess.run(
                    [binary, "--config", str(path), "config", verb, "ask.model", *value],
                    cwd=fixtures, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=4,
                )
            except subprocess.TimeoutExpired:
                raise AssertionError(f"config {verb} hung for {path.name}") from None

        # Prove the exact commands work on a regular config. Read permission
        # for others is allowed, but atomic replacement must be private.
        control = regular("regular.yaml", 0o644)
        got = run(control, "get")
        assert (got.returncode, got.stdout, got.stderr) == (0, OLD_VALUE + b"\n", b""), got
        updated = run(control, "set", NEW_VALUE)
        assert (updated.returncode, updated.stdout, updated.stderr) == (
            0, f"ask.model = {NEW_VALUE}\n".encode(), b"",
        ), updated
        assert stat.S_IMODE(control.stat().st_mode) == 0o600
        got = run(control, "get")
        assert (got.returncode, got.stdout, got.stderr) == (0, NEW_VALUE.encode() + b"\n", b""), got
        assert set(fixtures.iterdir()) == {control}, "temporary file survived successful set"
        assert not list(Path(env["TMPDIR"]).iterdir()), "temporary file escaped config directory"

        target = regular("a51-target-sentinel.yaml")
        linked = fixtures / "a51-symlink-sentinel.yaml"
        linked.symlink_to(target.name)
        missing = fixtures / "a51-missing-referent-sentinel.yaml"
        dangling = fixtures / "a51-dangling-sentinel.yaml"
        dangling.symlink_to(missing.name)
        hard_source = regular("a51-hard-source-sentinel.yaml")
        hard = fixtures / "a51-hardlink-sentinel.yaml"
        os.link(hard_source, hard)
        nonregular = fixtures / "a51-directory-sentinel.yaml"
        nonregular.mkdir(mode=0o700)
        (nonregular / "child").write_bytes(CONFIG)
        fifo = fixtures / "a51-fifo-sentinel.yaml"
        os.mkfifo(fifo, 0o600)
        group_write = regular("a51-group-write-sentinel.yaml", 0o620)
        world_write = regular("a51-world-write-sentinel.yaml", 0o602)

        before = snapshot(fixtures)
        for path in (linked, dangling, hard, nonregular, fifo, group_write, world_write):
            for verb, value in (("get", ()), ("set", (NEW_VALUE,))):
                result = run(path, verb, *value)
                label = (path.name, verb)
                assert result.returncode > 0, (label, "expected rejection, not success or signal", result)
                assert not result.stdout and result.stderr, (label, "expected stderr only", result)
                for marker in (OLD_VALUE, NEW_VALUE.encode(), b"-sentinel.yaml", os.fsencode(root)):
                    assert marker not in result.stderr, (label, "unsafe diagnostic", result.stderr)
                assert snapshot(fixtures) == before, (label, "fixture changed or temporary debris remains")
                assert not list(Path(env["TMPDIR"]).iterdir()), (label, "temporary debris in TMPDIR")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: config get/set reject unsafe file types, links, and modes without mutations or debris")
