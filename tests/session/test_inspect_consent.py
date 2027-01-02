#!/usr/bin/env python3
"""Blood-only: session inspection must not bypass opt-in or create storage.

Usage: python3 -B tests/session/test_inspect_consent.py /absolute/path/to/term-llm
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from session_inspect_fixture import DIALOGUE, NAMES, seed


def check(binary, root):
    env = {"PATH": os.defpath, "LC_ALL": "C.UTF-8", "TERM": "dumb",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key, leaf in {
        "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
        "XDG_STATE_HOME": "state", "XDG_CACHE_HOME": "cache",
        "XDG_RUNTIME_DIR": "run", "TMPDIR": "tmp",
    }.items():
        directory = root / leaf
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    work = root / "work"
    work.mkdir()

    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("{}\n", encoding="utf-8")
    config.chmod(0o600)

    # Keep the default Go location out of bounds even when explicitly named.
    # Verify readability using the very same snapshot at an isolated path.
    default_db = Path(env["XDG_DATA_HOME"]) / "term-llm" / "sessions.db"
    default_db.parent.mkdir(mode=0o700)
    fixture_dir = root / "fixture"
    fixture_dir.mkdir(mode=0o700)
    db = seed(fixture_dir)
    original = db.read_bytes()
    default_db.write_bytes(original)
    default_db.chmod(0o600)
    missing = db.with_name("absent.db")
    output = work / "denied.md"
    canaries = (*NAMES.values(), *DIALOGUE[2])

    def run(*args):
        return subprocess.run(
            [str(binary), "sessions", *args], cwd=work, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=10, check=False,
        )

    def unchanged():
        for snapshot in (db, default_db):
            assert set(snapshot.parent.iterdir()) == {snapshot}, "read created a database or sidecar"
            assert snapshot.read_bytes() == original, "read changed the seeded database"
        assert not list(work.iterdir()), "failed read created an export or other file"

    def denied(expected, *args):
        result = run(*args)
        assert result.returncode > 0 and not result.stdout, (args, result)
        assert expected in result.stderr, (args, result)
        assert not any(text in result.stderr for text in canaries), (args, result)
        unchanged()

    explicit = ("--session-db", str(db))
    listed = run(*explicit, "list")
    assert listed.returncode == 0 and NAMES[2] in listed.stdout, listed
    shown = run(*explicit, "show", "--json", "#2")
    assert shown.returncode == 0, shown
    messages = json.loads(shown.stdout)["messages"]
    assert DIALOGUE[2][0] in [message["text_content"] for message in messages], shown
    unchanged()

    # Default Go location is readable by default and also when named explicitly.
    listed_default = run("list")
    assert listed_default.returncode == 0 and NAMES[2] in listed_default.stdout, listed_default
    shown_default = run("show", "--json", "#2")
    assert shown_default.returncode == 0, shown_default
    default_msgs = json.loads(shown_default.stdout)["messages"]
    assert DIALOGUE[2][0] in [message["text_content"] for message in default_msgs], shown_default
    listed_explicit_default = run("--session-db", str(default_db), "list")
    assert listed_explicit_default.returncode == 0 and NAMES[2] in listed_explicit_default.stdout, listed_explicit_default
    unchanged()

    # --no-session and sessions.enabled: false disable all session reads cleanly.
    commands = (("list",), ("show", "--json", "#2"),
                ("export", "#2", str(output)))
    for command in commands:
        denied("session storage is disabled", "--no-session", *command)
        denied("session storage is disabled", *explicit, "--no-session", *command)

    config.write_text("sessions:\n  enabled: false\n", encoding="utf-8")
    for command in commands:
        denied("session storage is disabled", *command)
        denied("session storage is disabled", *explicit, *command)

    # An explicitly named but absent file is not a veto. Listing is empty;
    # lookup fails without creating either the database or the destination.
    config.write_text("{}\n", encoding="utf-8")
    absent = ("--session-db", str(missing))
    empty = run(*absent, "list")
    assert empty.returncode == 0 and empty.stdout == "No sessions found.\n", empty
    unchanged()
    for command in commands[1:]:
        denied("session not found", *absent, *command)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="consent-") as tmp:
        check(binary, Path(tmp).resolve())
    print("OK: inspection requires explicit consent and failed reads create no files")


if __name__ == "__main__":
    main()
