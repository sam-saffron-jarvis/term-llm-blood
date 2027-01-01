#!/usr/bin/env python3
"""Session export target safety: python3 -B tests/session/test_resume_export_targets.py ./term-llm.

Seeds one real transcript through the synthetic loopback fixture, then runs the
actual CLI in a temporary hierarchy. Checks exclusive private creation, refusal
of occupied files and symlink destinations, paths with spaces, malformed
operand counts and failed lookups without creating output or touching protected
files, links or the session database.
"""

import os
from pathlib import Path
import stat
import subprocess
import sys
import unittest

from chatgpt_driver import GPT


QUESTION = "What synthetic orchard note should the export keep?"
REPLY = "Keep the synthetic pear harvest line."
SIDECARS = ("-journal", "-wal", "-shm")
MAX_DIAGNOSTIC = 4096


class SessionExportTargets(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        cm = GPT()
        self.fixture = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.root = self.fixture.root
        self.root.chmod(0o700)
        self.fixture.turns = []
        self.fixture.env.update({
            "XDG_DATA_HOME": str(self.root / "xdg-data"),
            "XDG_CACHE_HOME": str(self.root / "xdg-cache"),
            "XDG_STATE_HOME": str(self.root / "xdg-state"),
            "TMPDIR": str(self.root),
        })
        self.store_dir = self.private_dir("private session store")
        self.db = self.store_dir / "targets.db"
        self.seed()

    def private_dir(self, name):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        self.assertTrue(path.is_relative_to(self.root), path)
        current = path
        while current != self.root:
            current.chmod(0o700)
            current = current.parent
        return path

    def run_cli(self, *args, umask=None, timeout=10):
        previous = os.umask(umask) if umask is not None else None
        try:
            return self.fixture.run(*args, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"CLI timed out after {timeout}s: {args!r}")
        finally:
            if previous is not None:
                os.umask(previous)

    def seed(self):
        self.fixture.turns = [REPLY]
        saved = self.run_cli("ask", "--session-db", self.db, QUESTION)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertEqual(saved.stderr, b"")
        self.assertIn(REPLY.encode("utf-8"), saved.stdout)
        self.assertEqual(len(self.fixture.requests), 1, "seed ask was retried or skipped")
        self.assertTrue(self.db.is_file(), "seed ask did not create the database")
        self.assertTrue(stat.S_ISREG(os.lstat(self.db).st_mode))
        self.assertEqual(stat.S_IMODE(os.lstat(self.db).st_mode), 0o600)

    def path_state(self, path):
        path = Path(path)
        st = os.lstat(path)
        body = path.read_bytes() if stat.S_ISREG(st.st_mode) else None
        link = os.readlink(path) if stat.S_ISLNK(st.st_mode) else None
        return (
            st.st_dev,
            st.st_ino,
            st.st_mode,
            st.st_nlink,
            st.st_uid,
            st.st_gid,
            st.st_size,
            st.st_mtime_ns,
            st.st_ctime_ns,
            body,
            link,
        )

    def dir_state(self, path):
        st = os.lstat(path)
        return (
            st.st_dev,
            st.st_ino,
            st.st_mode,
            st.st_uid,
            st.st_gid,
            st.st_mtime_ns,
            st.st_ctime_ns,
            tuple(sorted(os.listdir(path))),
        )

    def db_state(self):
        state = [self.path_state(self.db)]
        for suffix in SIDECARS:
            path = self.db.with_name(self.db.name + suffix)
            state.append(self.path_state(path) if os.path.lexists(path) else None)
        return tuple(state)

    def provider_traffic(self):
        return (
            self.fixture.gets,
            len(self.fixture.headers),
            len(self.fixture.requests),
        )

    def assert_failed(self, proc, label, expected=()):
        self.assertNotEqual(
            proc.returncode, 0, f"{label}: unexpectedly succeeded: {proc.stdout!r}"
        )
        self.assertGreater(proc.returncode, 0, f"{label}: exited on a signal")
        self.assertEqual(proc.stdout, b"", f"{label}: rejected command wrote success stdout")
        self.assertTrue(proc.stderr.strip(), f"{label}: missing diagnostic")
        self.assertLessEqual(
            len(proc.stderr), MAX_DIAGNOSTIC, f"{label}: diagnostic is not bounded"
        )
        for needle in expected:
            self.assertIn(
                needle.encode("utf-8"),
                proc.stderr,
                f"{label}: missing expected diagnostic detail {needle!r}",
            )
        for text in (QUESTION, REPLY):
            self.assertNotIn(
                text.encode("utf-8"),
                proc.stderr,
                f"{label}: leaked transcript text on stderr",
            )

    def assert_store_untouched(self, db_before, store_before, traffic_before, label):
        self.assertEqual(self.db_state(), db_before, f"{label}: database changed")
        self.assertEqual(
            self.dir_state(self.store_dir),
            store_before,
            f"{label}: session database directory changed",
        )
        self.assertEqual(
            self.provider_traffic(),
            traffic_before,
            f"{label}: export contacted the provider",
        )

    def test_paths_with_spaces_create_private_exclusive_output(self):
        out_dir = self.private_dir("export targets with spaces")
        out = out_dir / "saved conversation with spaces.md"
        self.assertEqual(os.listdir(out_dir), [])
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()

        # A zero umask proves the writer supplies 0600 rather than inheriting it.
        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "#1", str(out), umask=0
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(
            proc.stdout.decode("utf-8"), f"Exported 2 messages to {out}\n"
        )

        info = os.lstat(out)
        self.assertTrue(stat.S_ISREG(info.st_mode), "export output is not a regular file")
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)
        exported = out.read_text(encoding="utf-8")
        self.assertIn(QUESTION, exported)
        self.assertIn(REPLY, exported)
        self.assertEqual(os.listdir(out_dir), [out.name])
        self.assert_store_untouched(db_before, store_before, traffic, "spaces export")

    def test_occupied_file_and_symlink_targets_are_refused(self):
        target_dir = self.private_dir("protected export targets")
        protected = target_dir / "protected occupied file.md"
        protected.write_bytes(b"protected occupied canary\n")
        protected.chmod(0o640)
        protected_before = self.path_state(protected)
        dir_before = self.dir_state(target_dir)
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()

        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "#1", str(protected)
        )
        self.assert_failed(proc, "occupied destination")
        self.assertEqual(
            self.path_state(protected),
            protected_before,
            "occupied export target was modified",
        )
        self.assertEqual(self.dir_state(target_dir), dir_before)
        self.assert_store_untouched(
            db_before, store_before, traffic, "occupied destination"
        )

        target = target_dir / "missing dangling target with spaces.md"
        link = target_dir / "dangling export link with spaces.md"
        os.symlink(target, link)
        link_before = self.path_state(link)
        dir_before = self.dir_state(target_dir)
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()
        self.assertFalse(os.path.lexists(target))

        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "#1", str(link)
        )
        self.assert_failed(proc, "dangling symlink destination")
        self.assertFalse(os.path.lexists(target), "dangling symlink target was created")
        self.assertEqual(
            self.path_state(link), link_before, "dangling symlink destination changed"
        )
        self.assertEqual(self.dir_state(target_dir), dir_before)
        self.assert_store_untouched(
            db_before, store_before, traffic, "dangling symlink destination"
        )

        alias = target_dir / "link to protected file.md"
        os.symlink(protected, alias)
        alias_before = self.path_state(alias)
        dir_before = self.dir_state(target_dir)
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()

        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "#1", str(alias)
        )
        self.assert_failed(proc, "existing symlink destination")
        self.assertEqual(
            self.path_state(protected),
            protected_before,
            "symlink export followed into the protected file",
        )
        self.assertEqual(
            self.path_state(alias), alias_before, "existing symlink destination changed"
        )
        self.assertEqual(self.dir_state(target_dir), dir_before)
        self.assert_store_untouched(
            db_before, store_before, traffic, "existing symlink destination"
        )

    def test_malformed_operands_do_not_create_output(self):
        target_dir = self.private_dir("malformed export targets")
        first = target_dir / "first should stay absent.md"
        second = target_dir / "second should stay absent.md"
        blank_out = target_dir / "blank selector output.md"
        long_out = target_dir / "long selector output.md"
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()

        root_before = sorted(os.listdir(self.root))
        proc = self.run_cli("--session-db", self.db, "sessions", "export")
        self.assert_failed(proc, "missing selector")
        self.assertEqual(
            sorted(os.listdir(self.root)), root_before, "missing selector wrote default output"
        )
        self.assert_store_untouched(db_before, store_before, traffic, "missing selector")

        root_before = sorted(os.listdir(self.root))
        proc = self.run_cli("--session-db", self.db, "sessions", "export", "--")
        self.assert_failed(proc, "missing selector after delimiter")
        self.assertEqual(sorted(os.listdir(self.root)), root_before)
        self.assert_store_untouched(
            db_before, store_before, traffic, "missing selector after delimiter"
        )

        dir_before = self.dir_state(target_dir)
        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "#1", str(first), str(second)
        )
        self.assert_failed(proc, "extra operand")
        self.assertFalse(os.path.lexists(first), "extra-operand export created its path")
        self.assertFalse(os.path.lexists(second), "extra-operand export created a trailing path")
        self.assertEqual(self.dir_state(target_dir), dir_before)
        self.assert_store_untouched(db_before, store_before, traffic, "extra operand")

        for label, selector, out in (
            ("blank selector", "", blank_out),
            ("oversized selector", "x" * 513, long_out),
        ):
            with self.subTest(label=label):
                dir_before = self.dir_state(target_dir)
                proc = self.run_cli(
                    "--session-db", self.db, "sessions", "export", selector, str(out)
                )
                self.assert_failed(proc, label)
                self.assertFalse(os.path.lexists(out), f"{label}: export created output")
                self.assertEqual(self.dir_state(target_dir), dir_before)
                self.assert_store_untouched(db_before, store_before, traffic, label)

    def test_failed_lookup_does_not_create_output(self):
        target_dir = self.private_dir("failed lookup export targets")
        out = target_dir / "missing session export.md"
        db_before = self.db_state()
        store_before = self.dir_state(self.store_dir)
        traffic = self.provider_traffic()

        for label, selector, destination in (
            ("missing selector target", "no-such-session", out),
            ("wildcard selector target", "%", target_dir / "wildcard miss export.md"),
        ):
            with self.subTest(label=label):
                dir_before = self.dir_state(target_dir)
                proc = self.run_cli(
                    "--session-db",
                    self.db,
                    "sessions",
                    "export",
                    selector,
                    str(destination),
                )
                self.assert_failed(proc, label, expected=("session not found",))
                self.assertFalse(
                    os.path.lexists(destination), f"{label}: failed lookup created output"
                )
                self.assertEqual(self.dir_state(target_dir), dir_before)
                self.assert_store_untouched(db_before, store_before, traffic, label)

        root_before = sorted(os.listdir(self.root))
        proc = self.run_cli(
            "--session-db", self.db, "sessions", "export", "no-such-session"
        )
        self.assert_failed(
            proc, "missing session default output", expected=("session not found",)
        )
        self.assertEqual(
            sorted(os.listdir(self.root)),
            root_before,
            "failed lookup created a default export file",
        )
        self.assert_store_untouched(
            db_before, store_before, traffic, "missing session default output"
        )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
