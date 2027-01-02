#!/usr/bin/env python3
"""Session sidecar guardrails: python3 -B tests/session/test_history_sidecars.py ./term-llm."""

import hashlib
import json
import os
import re
import stat
import sys
import unittest
from pathlib import Path

from chatgpt_driver import GPT


SUFFIXES = ("-journal", "-wal", "-shm")
SESSION_ROW = r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"
SEED_QUESTION = "What did the synthetic sidecar orchard report?"
SEED_REPLY = "The sidecar orchard reported seven sealed jars."
SEARCH_WORD = "orchard"


def sidecar(db, suffix):
    return db.with_name(db.name + suffix)


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def full_lstat(path):
    st = os.lstat(path)
    return (
        st.st_ino,
        st.st_mode,
        st.st_nlink,
        st.st_size,
        st.st_uid,
        st.st_gid,
        st.st_atime_ns,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


def db_lstat(path):
    st = os.lstat(path)
    return (st.st_ino, st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class SidecarGuardrails(unittest.TestCase):
    maxDiff = None

    def session_cli(self, fixture, db, *args):
        return fixture.run("--session-db", db, "sessions", *args)

    def run_ask(self, fixture, db, question, reply, *, umask=None):
        fixture.turns.append(reply)
        before = len(fixture.requests)
        previous = os.umask(umask) if umask is not None else None
        try:
            proc = fixture.run("ask", "--session-db", db, question)
        finally:
            if previous is not None:
                os.umask(previous)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(reply.encode("utf-8"), proc.stdout)
        self.assertEqual(len(fixture.requests), before + 1, "ask retried or skipped completion")
        return proc

    def assert_sidecars(self, db, present=None):
        for suffix in SUFFIXES:
            path = sidecar(db, suffix)
            self.assertEqual(
                os.path.lexists(path),
                path == present,
                f"unexpected sidecar state: {path.name}",
            )

    def assert_db_unchanged(self, db, digest, state, phase):
        current = os.lstat(db)
        self.assertTrue(stat.S_ISREG(current.st_mode), phase)
        self.assertEqual(stat.S_IMODE(current.st_mode), 0o600, phase)
        self.assertEqual(db_lstat(db), state, f"{phase}: main database metadata changed")
        self.assertEqual(file_digest(db), digest, f"{phase}: main database bytes changed")

    def assert_artifacts_unchanged(self, artifact, before, canary, canary_before, phase):
        self.assertEqual(full_lstat(artifact), before, f"{phase}: sidecar metadata changed")
        if canary is not None:
            self.assertEqual(full_lstat(canary), canary_before, f"{phase}: canary metadata changed")

    def exercise_sidecar(self, fixture, db, index, kind, suffix, number, session_id, digest, state):
        artifact = sidecar(db, suffix)
        canary = None
        canary_payload = None
        if kind == "writable":
            payload = f"SIDECAR-{suffix[1:].upper()}-BYTES-{index}".encode()
            artifact.write_bytes(payload)
            artifact.chmod(0o660)
        else:
            payload = None
            canary_payload = f"CANARY-{suffix[1:].upper()}-UNTOUCHED-{index}".encode()
            canary_dir = fixture.root / "canary"
            canary_dir.mkdir(mode=0o700, exist_ok=True)
            canary = canary_dir / f"target-{suffix[1:]}-{index}.bin"
            canary.write_bytes(canary_payload)
            canary.chmod(0o600)
            os.symlink(canary, artifact)

        self.assert_sidecars(db, artifact)
        if canary is not None:
            self.assertTrue(artifact.is_symlink(), artifact)
            self.assertEqual(os.readlink(artifact), str(canary))
        artifact_before = full_lstat(artifact)
        canary_before = full_lstat(canary) if canary is not None else None

        hidden = [
            str(db).encode(),
            str(artifact).encode(),
            str(fixture.config).encode(),
            SEARCH_WORD.encode(),
            SEED_QUESTION.encode(),
            SEED_REPLY.encode(),
        ]
        if payload is not None:
            hidden.append(payload)
        if canary is not None:
            hidden.extend([str(canary).encode(), canary_payload])

        # Every read entry point must reject the sidecar without a transcript.
        for args in (("list",), ("show", f"#{number}"), ("search", SEARCH_WORD)):
            proc = self.session_cli(fixture, db, *args)
            self.assertEqual(proc.returncode, 1, (args, proc.stdout, proc.stderr))
            self.assertEqual(proc.stdout, b"", (args, proc.stdout))
            self.assertTrue(proc.stderr.strip(), args)
            self.assertLessEqual(len(proc.stderr), 4096, (args, len(proc.stderr)))
            diagnostics = proc.stdout + proc.stderr
            for needle in hidden:
                self.assertNotIn(needle, diagnostics, (args, needle))

        self.assert_sidecars(db, artifact)
        self.assert_artifacts_unchanged(artifact, artifact_before, canary, canary_before, "read")
        self.assert_db_unchanged(db, digest, state, "read")

        # A successful ask must continue normally while its save is rejected.
        marker = f"SIDECARSAVEGUARD{index}"
        question = f"Can the guarded save {marker} persist?"
        reply = f"Guarded reply {marker} must not be stored."
        saved = self.run_ask(fixture, db, question, reply)
        self.assertIn(b"warning: session", saved.stderr.lower(), saved.stderr)
        self.assertLessEqual(len(saved.stderr), 4096, len(saved.stderr))
        self.assertNotIn(b"warning:", saved.stdout.lower(), saved.stdout)
        save_hidden = [
            str(db).encode(),
            str(artifact).encode(),
            question.encode(),
            reply.encode(),
        ]
        if canary is not None:
            save_hidden.extend([str(canary).encode(), canary_payload])
        for needle in save_hidden:
            self.assertNotIn(needle, saved.stderr, needle)

        self.assert_sidecars(db, artifact)
        self.assert_artifacts_unchanged(artifact, artifact_before, canary, canary_before, "save")
        self.assert_db_unchanged(db, digest, state, "save")
        if kind == "writable":
            self.assertEqual(artifact.read_bytes(), payload)
        else:
            self.assertEqual(os.readlink(artifact), str(canary))
            self.assertEqual(canary.read_bytes(), canary_payload)

        # Remove only the synthetic artifact; the seeded turn must still be alone.
        artifact.unlink()
        self.assert_sidecars(db, None)
        listing = self.session_cli(fixture, db, "list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        listing_text = listing.stdout.decode("utf-8")
        self.assertEqual(re.findall(SESSION_ROW, listing_text), [(number, session_id)], listing_text)
        self.assertNotIn(marker, listing_text)
        self.assertNotIn(question, listing_text)

        shown = self.session_cli(fixture, db, "show", "--json", f"#{number}")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        shown_text = shown.stdout.decode("utf-8")
        detail = json.loads(shown_text)
        self.assertEqual(detail["session"]["id"], session_id)
        self.assertEqual(detail["session"]["user_turns"], 1)
        self.assertEqual(
            [message["text_content"] for message in detail["messages"]],
            [SEED_QUESTION, SEED_REPLY],
        )
        self.assertNotIn(marker, shown_text)

        missing = self.session_cli(fixture, db, "search", marker)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        missing_text = missing.stdout.decode("utf-8")
        self.assertEqual(re.findall(SESSION_ROW, missing_text), [], missing_text)
        self.assertNotIn(SEED_REPLY, missing_text)

        self.assert_sidecars(db, None)
        self.assert_db_unchanged(db, digest, state, "cleanup")

    def test_sidecars_do_not_change_or_append(self):
        with GPT() as fixture:
            db = fixture.root / "history.db"
            fixture.turns = []
            seeded = self.run_ask(fixture, db, SEED_QUESTION, SEED_REPLY, umask=0)
            self.assertNotIn(str(db).encode(), seeded.stdout + seeded.stderr)

            current = os.lstat(db)
            self.assertTrue(stat.S_ISREG(current.st_mode), current)
            self.assertEqual(stat.S_IMODE(current.st_mode), 0o600, oct(current.st_mode))
            self.assertEqual(current.st_nlink, 1)
            self.assertEqual(current.st_uid, os.geteuid())
            with open(db, "rb") as handle:
                self.assertEqual(handle.read(16), b"SQLite format 3\x00")
            self.assert_sidecars(db, None)

            seeded_list = self.session_cli(fixture, db, "list")
            self.assertEqual(seeded_list.returncode, 0, seeded_list.stderr)
            rows = re.findall(SESSION_ROW, seeded_list.stdout.decode("utf-8"))
            self.assertEqual(len(rows), 1, seeded_list.stdout)
            number, session_id = rows[0]

            digest = file_digest(db)
            state = db_lstat(db)
            cases = [(suffix, kind) for suffix in SUFFIXES for kind in ("writable", "symlink")]
            for index, (suffix, kind) in enumerate(cases, 1):
                with self.subTest(kind=kind, suffix=suffix):
                    self.exercise_sidecar(
                        fixture, db, index, kind, suffix, number, session_id, digest, state
                    )

            self.assert_sidecars(db, None)
            self.assert_db_unchanged(db, digest, state, "final")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
