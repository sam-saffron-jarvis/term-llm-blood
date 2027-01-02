#!/usr/bin/env python3
"""Blood-only snapshot boundary: python3 -B tests/session/test_inspect_readonly.py /abs/term-llm."""

import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from session_inspect_fixture import DIALOGUE, IDS, NAMES, seed


SIDECARS = ("-wal", "-shm", "-journal")


def file_state(path):
    st = path.lstat()
    assert stat.S_ISREG(st.st_mode), path.name
    # Reading may legitimately update atime; replacement and writes may not.
    return (st.st_dev, st.st_ino, st.st_mode, st.st_nlink,
            st.st_mtime_ns, st.st_ctime_ns, path.read_bytes())


def private_environment(root):
    env = {"PATH": os.defpath, "LC_ALL": "C"}
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        directory = root / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("{}\n", encoding="utf-8")
    config.chmod(0o600)
    env["TERM_LLM_CONFIG"] = str(config)
    return env


def exercise(binary, root):
    env = private_environment(root)
    original = seed(root)
    # These characters must be treated as literal filename bytes, not URI syntax.
    db = original.rename(root / "session snapshot %?#.sqlite3")
    # An offline, checkpointed WAL-mode snapshot still has a WAL-mode header.
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        # A newly enabled WAL can have no frames yet (-1 counters).
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    assert stat.S_IMODE(db.lstat().st_mode) == 0o600
    before = file_state(db)
    assert before[-1][18:20] == b"\x02\x02"
    sidecars = tuple(db.with_name(db.name + suffix) for suffix in SIDECARS)
    export = root / "chosen.md"
    refused = root / "refused.md"
    baseline = set(root.rglob("*"))

    def unchanged(*allowed):
        assert file_state(db) == before, "source snapshot bytes or identity changed"
        for sidecar in sidecars:
            assert os.path.lexists(sidecar) == (sidecar in allowed), sidecar.name
        current = set(root.rglob("*"))
        expected = baseline.union(allowed)
        assert current == expected, (current - expected, expected - current)

    def run(*args):
        return subprocess.run(
            [str(binary), "sessions", "--session-db", str(db), *args],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", timeout=15,
        )

    unchanged()
    listing = run("list")
    assert listing.returncode == 0, listing.stderr
    for name in NAMES.values():
        assert name in listing.stdout, listing.stdout
    unchanged()

    shown = run("show", "--json", "#2")
    assert shown.returncode == 0, shown.stderr
    detail = json.loads(shown.stdout)
    assert detail["session"]["id"] == IDS[2], detail["session"]
    assert detail["session"]["number"] == 2, detail["session"]
    unchanged()

    exported = run("export", "#2", str(export))
    assert exported.returncode == 0, exported.stderr
    output = export.read_text(encoding="utf-8")
    for text in DIALOGUE[2]:
        assert text in output, ("missing dialogue in chosen export", text)
    export_before = file_state(export)
    unchanged(export)

    # Sidecar files cannot be opened directly as a session database.
    for sidecar in sidecars:
        marker = b"SYNTHETIC SIDECAR - DO NOT OPEN"
        sidecar.write_bytes(marker)
        sidecar.chmod(0o600)
        sidecar_before = file_state(sidecar)
        for args in (("list",), ("show", "--json", "#2"),
                     ("export", "#2", str(refused))):
            result = subprocess.run(
                [str(binary), "sessions", "--session-db", str(sidecar), *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding="utf-8", timeout=15,
            )
            assert result.returncode == 1, (args, result.stdout, result.stderr)
            assert result.stdout == "", (args, result.stdout)
            assert "session storage unavailable" in result.stderr, (args, result.stderr)
            assert str(sidecar) not in result.stderr, result.stderr
            assert marker.decode("ascii") not in result.stderr, result.stderr
            assert file_state(sidecar) == sidecar_before, sidecar.name
            assert file_state(export) == export_before, "chosen export changed"
            unchanged(export, sidecar)
        sidecar.unlink()
        unchanged(export)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="readonly-") as work:
        exercise(Path(sys.argv[1]), Path(work).resolve())
