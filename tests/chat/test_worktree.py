#!/usr/bin/env python3
"""Pinned Go worktree journeys: refusal, migration, promotion and browser."""

import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

from chat_session_fixture import OfflineChat

DOWN = b"\x1b[B"
ESC = b"\x1b"


def git(repo, *args, env):
    return subprocess.check_output(["git", "-C", str(repo), *args], env=env, text=True,
                                   stderr=subprocess.STDOUT).rstrip("\n")


def seed(chat):
    repo = chat.cwd.resolve()
    env = dict(chat.env, GIT_CONFIG_NOSYSTEM="1")
    git(repo, "init", "-b", "main", env=env)
    git(repo, "config", "user.email", "worktree@example.invalid", env=env)
    git(repo, "config", "user.name", "Fixture", env=env)
    (repo / "tracked.txt").write_text("initial\n")
    (repo / ".gitignore").write_text("sessions.db*\n")
    git(repo, "add", "--", ".gitignore", "tracked.txt", env=env)
    git(repo, "commit", "-m", "fixture", env=env)
    digest = hashlib.sha256(os.fsencode(repo)).hexdigest()[:8]
    bucket = chat.home / "data" / "term-llm" / "worktrees" / f"workspace-{digest}"
    return repo, env, bucket


def close_dialog(tty):
    # ESC is only finalized after the decoder rules out a CSI/Alt sequence.
    tty.send(ESC)
    time.sleep(.15)
    tty.screen()


def shut_down(tty, variant):
    tty.send(b"\x15/quit\r" if variant == "blood" else b"\x03\x03")


def worktree_roundtrip(binary, root, variant):
    with OfflineChat(binary, root, variant, rows=35, cols=148) as chat:
        repo, env, bucket = seed(chat)
        wt = bucket / "migration"
        (repo / "tracked.txt").write_text("staged\n")
        git(repo, "add", "tracked.txt", env=env)
        (repo / "tracked.txt").write_text("unstaged\n")
        (repo / "extra.txt").write_text("untracked\n")
        before = git(repo, "status", "--porcelain", env=env)
        with chat.launch("--no-search") as tty:
            tty.expect("fixture:latest")
            tty.send(b"/wt new migration\r")
            tty.expect("Created and switched to worktree migration")
            assert git(repo, "status", "--porcelain", env=env) == ""
            assert git(wt, "status", "--porcelain", env=env) == before
            assert git(wt, "show", ":tracked.txt", env=env) == "staged"
            assert not git(repo, "stash", "list", env=env)
            tty.send(b"/worktree pwd\r")
            tty.expect(str(wt))
            tty.send(b"/worktree diff\r")
            tty.expect("Worktree Diff")
            tty.expect("+unstaged")
            tty.expect("+untracked")
            close_dialog(tty)
            # A dirtiness refusal is not a confirmation that can be accepted later.
            tty.send(b"/worktree remove\r")
            tty.expect("Worktree has changes; use /worktree rm --force to remove it.")
            assert git(wt, "status", "--porcelain", env=env) == before
            tty.send(b"/worktree browse\r")
            tty.expect("Worktree Browser")
            tty.expect("dirty:2")
            tty.send(b"i")
            tty.expect("Worktree Details")
            tty.expect("untracked")
            tty.send(b"q")
            tty.expect("Worktree Browser")
            tty.send(b"d")
            tty.expect("Remove migration?")
            tty.send(b"n")
            tty.expect("[d] delete")
            assert git(wt, "status", "--porcelain", env=env) == before
            tty.send(b"dyy" if variant == "blood" else b"d")
            tty.expect("Remove migration?")
            assert git(wt, "status", "--porcelain", env=env) == before
            tty.send(b"y")
            tty.expect("FORCE REMOVE?")
            if variant == "blood":
                tty.send(b"\x1b[200~y\x1b[201~")
                tty.expect("FORCE REMOVE?")
                assert git(wt, "status", "--porcelain", env=env) == before
            tty.send(b"n")
            tty.expect("[d] delete")
            assert git(wt, "status", "--porcelain", env=env) == before
            tty.send(b"q")
            time.sleep(.15)

            tty.send(b"/worktree promote\r")
            tty.expect("Result: changes are staged and uncommitted on the root checkout.")
            assert not wt.exists()
            assert git(repo, "show", ":tracked.txt", env=env) == "unstaged"
            assert git(repo, "show", ":extra.txt", env=env) == "untracked"
            assert git(repo, "log", "-1", "--format=%s", env=env) == "fixture"
            close_dialog(tty)
            tty.send(b"/worktree pwd\r")
            tty.expect(str(repo))
            shut_down(tty, variant)


def branch_and_browser(binary, root, variant):
    with OfflineChat(binary, root, variant, rows=35, cols=148) as chat:
        repo, env, bucket = seed(chat)
        (repo / "root-only.txt").write_text("root remains dirty\n")
        wt = bucket / "branch-copy"
        with chat.launch("--no-search") as tty:
            tty.expect("fixture:latest")
            tty.send(b"/worktree\r")
            tty.expect("Worktree Commands")
            close_dialog(tty)
            tty.send(b"/worktree new branch-copy --clean --base HEAD\r")
            tty.expect("Created and switched to worktree branch-copy")
            assert (repo / "root-only.txt").exists() and not (wt / "root-only.txt").exists()
            (wt / "tracked.txt").write_text("dirty branch\n")
            (wt / "extra.txt").write_text("dirty untracked\n")
            tty.send(b"/worktree promote\r")
            tty.expect("The root checkout is dirty.")
            tty.send(DOWN + b"\r")
            tty.expect("leaving the root checkout unchanged")
            assert (repo / "tracked.txt").read_text() == "initial\n"
            assert (repo / "root-only.txt").read_text() == "root remains dirty\n"
            assert (wt / "tracked.txt").read_text() == "dirty branch\n"
            tty.send(b"/worktree promote --branch\r")
            tty.expect("Promote not attempted: the root checkout has uncommitted changes.")
            close_dialog(tty)
            assert git(repo, "branch", "--list", "branch-copy", env=env) == ""
            (repo / "root-only.txt").unlink()
            tty.send(b"/worktree promote --branch\r")
            tty.expect("Your dirty worktree changes are staged/uncommitted there.")
            assert git(repo, "branch", "--show-current", env=env) == "branch-copy"
            assert git(repo, "show", ":tracked.txt", env=env) == "dirty branch"
            assert git(repo, "show", ":extra.txt", env=env) == "dirty untracked"
            assert git(wt, "status", "--porcelain", env=env) == " M tracked.txt\n?? extra.txt"
            close_dialog(tty)
            tty.send(b"/worktree switch branch-copy\r")
            tty.expect("Switched worktree to")
            tty.send(b"/worktree root\r")
            tty.expect("Back on root checkout:")
            tty.send(b"/worktree browse\r")
            tty.expect("Worktree Browser")
            tty.expect("branch-copy")
            tty.send(b"\r")
            tty.expect("Switched worktree to")
            tty.send(b"/worktree rm --force\r")
            tty.expect("Removed worktree.")
            assert not wt.exists()
            tty.send(b"/worktree browse\r")
            tty.expect("Worktree Browser")
            tty.send(b"n")
            tty.expect("Create Worktree")
            tty.send(b"no-create" + ESC)
            tty.expect("Worktree Browser")
            assert not (bucket / "no-create").exists()
            tty.send(b"n")
            tty.expect("Create Worktree")
            tty.send(b"from-browser\t\tchosen-branch\r")
            tty.expect("Created and switched to worktree from-browser")
            assert git(bucket / "from-browser", "branch", "--show-current", env=env) == "chosen-branch"
            shut_down(tty, variant)


def saved_binding(db):
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
        canonical = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='sessions'").fetchone()
        if canonical:
            return connection.execute("SELECT id,cwd,worktree_dir FROM sessions ORDER BY number LIMIT 1").fetchone()
        return connection.execute("SELECT id,cwd,worktree_dir FROM blood_sessions "
                                  "JOIN blood_session_worktrees USING(number) ORDER BY number LIMIT 1").fetchone()


def saved_session_protection(binary, root, variant):
    with OfflineChat(binary, root, variant, rows=35, cols=148) as chat:
        repo, env, bucket = seed(chat)
        wt = bucket / "shared"
        chat.reply("saved in the worktree")
        with chat.launch("--no-search") as tty:
            tty.expect("fixture:latest")
            tty.send(b"/wt new shared --clean\r")
            tty.expect("Created and switched to worktree shared")
            tty.send(b"Record the directory\r")
            tty.expect("saved in the worktree")
            if variant == "blood":
                tty.expect_idle()
            else:
                time.sleep(.15)
            shut_down(tty, variant)
        sid, cwd, linked = saved_binding(chat.db)
        assert Path(cwd).resolve() == wt.resolve()
        assert Path(linked).resolve() == wt.resolve()
        with chat.launch("--no-search", f"--resume={sid}") as tty:
            tty.expect("saved in the worktree")
            tty.send(b"/wt pwd\r")
            tty.expect(str(wt))
            shut_down(tty, variant)

        # Go completes a session on clean exit. Model the other terminal
        # still owning its checkout with an active fixture row.
        with sqlite3.connect(chat.db) as connection:
            canonical = connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='sessions'").fetchone()
            if canonical:
                connection.execute("UPDATE sessions SET status='active' WHERE id=?", (sid,))
        (wt / "extra.txt").write_text("preserve other sessions' work\n")
        with chat.launch("--no-search") as tty:
            tty.expect("fixture:latest")
            tty.send(b"/wt rm shared\r")
            tty.expect("Worktree is used by 1 other session(s); use --force to remove it.")
            # Go retains the command on usage refusal.
            tty.send(b"\x15")
            tty.send(b"/wt switch shared\r")
            tty.expect("Switched worktree to")
            tty.send(b"/wt promote\r")
            tty.expect("Remove Promoted Worktree?")
            tty.send(DOWN + b"\r")
            tty.expect("Cleanup: kept the source")
            assert wt.exists()
            assert git(repo, "show", ":extra.txt", env=env) == "preserve other sessions' work"
            assert (wt / "extra.txt").read_text() == "preserve other sessions' work\n"
            assert saved_binding(chat.db) == (sid, cwd, linked)
            close_dialog(tty)
            shut_down(tty, variant)


def conflicting_promotion(binary, root, variant):
    with OfflineChat(binary, root, variant, rows=35, cols=148) as chat:
        repo, env, bucket = seed(chat)
        wt = bucket / "conflict"
        with chat.launch("--no-search") as tty:
            tty.expect("fixture:latest")
            tty.send(b"/wt new conflict --clean\r")
            tty.expect("Created and switched to worktree conflict")
            (repo / "tracked.txt").write_text("root version\n")
            git(repo, "commit", "-am", "root advances", env=env)
            (wt / "tracked.txt").write_text("conflicting source\n")
            tty.send(b"/wt promote\r")
            tty.expect("Assisted Worktree Recovery")
            tty.expect("Conflicts: tracked.txt")
            tty.send(DOWN + b"\r")
            tty.expect("leaving the root checkout clean")
            assert git(repo, "status", "--porcelain", env=env) == ""
            assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists()
            assert (repo / "tracked.txt").read_text() == "root version\n"
            assert (wt / "tracked.txt").read_text() == "conflicting source\n"
            assert not chat.requests
            shut_down(tty, variant)


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    variant = sys.argv[2] if len(sys.argv) > 2 else "blood"
    with tempfile.TemporaryDirectory(prefix="wt-chat-") as temp:
        root = Path(temp).resolve()
        worktree_roundtrip(binary, root / "roundtrip", variant)
        branch_and_browser(binary, root / "branch", variant)
        saved_session_protection(binary, root / "saved", variant)
        conflicting_promotion(binary, root / "conflict", variant)
    print("OK: worktree migration, diff, browser refusal, dirty-root refusal, promotion and persisted binding")
