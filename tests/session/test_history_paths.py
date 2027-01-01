#!/usr/bin/env python3
"""Session path-scope guardrails: python3 -B tests/session/test_history_paths.py ./term-llm."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import unittest

from chatgpt_driver import GPT


QUESTION = "Synthetic path question for isolated storage."
REPLY = "Synthetic path reply from loopback fixture."
MAX_DIAGNOSTIC = 4096
SIDECARS = ("-journal", "-wal", "-shm")


class SessionPathScope(unittest.TestCase):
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
            "TMPDIR": str(self.root),
        })

    def private_dir(self, path):
        path = Path(path)
        if not path.is_absolute():
            path = self.root / path
        self.assertTrue(path.is_relative_to(self.root), path)
        path.mkdir(parents=True, exist_ok=True)
        current = path
        while current != self.root:
            current.chmod(0o700)
            current = current.parent
        return path

    def run_cli(self, *args, timeout=10):
        try:
            return self.fixture.run(*args, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"CLI timed out after {timeout}s: {args!r}")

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

    def provider_traffic(self):
        return (
            self.fixture.gets,
            len(self.fixture.headers),
            len(self.fixture.requests),
        )

    def check_diagnostic(self, stderr, db, label, forbidden=()):
        self.assertTrue(stderr.strip(), f"{label}: missing diagnostic")
        self.assertLessEqual(
            len(stderr), MAX_DIAGNOSTIC, f"{label}: diagnostic is not bounded"
        )
        text = str(db)
        self.assertNotIn(
            text.encode(), stderr, f"{label}: raw session path echoed on stderr"
        )
        if text.startswith("/"):
            parent = str(Path(text).parent).encode()
            self.assertNotIn(
                parent, stderr, f"{label}: raw session parent echoed on stderr"
            )
        for needle in forbidden:
            self.assertNotIn(
                needle.encode(), stderr, f"{label}: leaked {needle!r} on stderr"
            )
        lowered = stderr.lower()
        for word in (
            b"sqlite",
            b"select ",
            b"insert ",
            b"pragma",
            b"no such table",
            b"syntax error",
            QUESTION.lower().encode(),
            REPLY.lower().encode(),
        ):
            self.assertNotIn(word, lowered, f"{label}: leaked {word!r} on stderr")

    def assert_read_rejected(self, db, label, forbidden=()):
        traffic = self.provider_traffic()
        proc = self.run_cli("--session-db", db, "sessions", "list")
        self.assertEqual(
            self.provider_traffic(),
            traffic,
            f"{label}: sessions reader contacted the provider",
        )
        self.assertEqual(
            proc.returncode,
            1,
            f"{label}: returncode={proc.returncode} stdout={proc.stdout!r} "
            f"stderr={proc.stderr!r}",
        )
        self.assertEqual(proc.stdout, b"", f"{label}: rejected read wrote stdout")
        self.check_diagnostic(proc.stderr, db, f"{label} read", forbidden)
        return proc

    def assert_ask_rejected(self, db, label, forbidden=()):
        self.fixture.turns.append(REPLY)
        before = len(self.fixture.requests)
        proc = self.run_cli("ask", "--session-db", db, QUESTION)
        self.assertEqual(
            proc.returncode,
            0,
            f"{label}: ask failed: stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
        self.assertEqual(
            len(self.fixture.requests),
            before + 1,
            f"{label}: rejected save retried or skipped completion",
        )
        self.assertIn(
            REPLY.encode(), proc.stdout, f"{label}: completion output was changed"
        )
        self.assertNotIn(
            b"warning", proc.stdout.lower(), f"{label}: warning leaked onto stdout"
        )
        self.assertIn(
            b"warning: session",
            proc.stderr.lower(),
            f"{label}: missing bounded session warning",
        )
        self.check_diagnostic(proc.stderr, db, f"{label} save", forbidden)
        return proc

    def assert_listing(self, db):
        traffic = self.provider_traffic()
        proc = self.run_cli("--session-db", db, "sessions", "list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"", proc.stderr)
        self.assertEqual(
            self.provider_traffic(), traffic, "sessions list contacted the provider"
        )
        text = proc.stdout.decode("utf-8")
        self.assertIn("#1", text)
        self.assertIn("ask", text)
        self.assertIn("chatgpt", text)
        self.assertIn("turns=1", text)
        self.assertIn(QUESTION, text)
        return text

    def seed_db(self, parent, name="seed.db"):
        parent = self.private_dir(parent)
        db = parent / name
        self.fixture.turns.append(REPLY)
        before = len(self.fixture.requests)
        proc = self.run_cli("ask", "--session-db", db, QUESTION)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"", f"seed ask warning: {proc.stderr!r}")
        self.assertIn(REPLY.encode(), proc.stdout)
        self.assertEqual(
            len(self.fixture.requests), before + 1, "seed ask was retried"
        )
        st = os.lstat(db)
        self.assertTrue(stat.S_ISREG(st.st_mode), "seed DB is not a regular file")
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600, oct(st.st_mode))
        self.assertEqual(st.st_nlink, 1)
        self.assertEqual(st.st_uid, os.geteuid())
        self.assert_listing(db)
        return db

    def test_file_symlinks_rejected_without_target_changes(self):
        parent = self.private_dir(self.root / "file-symlink")
        seed = self.seed_db(parent, "seed.db")
        seed_before = self.path_state(seed)
        link = parent / "file-link-canary.db"
        os.symlink(seed, link)
        link_before = self.path_state(link)
        dir_before = self.dir_state(parent)
        hidden = ["file-link-canary", str(seed)]

        self.assert_read_rejected(link, "file symlink", hidden)
        self.assertEqual(self.path_state(seed), seed_before)
        self.assertEqual(self.path_state(link), link_before)
        self.assertEqual(self.dir_state(parent), dir_before)

        self.assert_ask_rejected(link, "file symlink save", hidden)
        self.assertEqual(self.path_state(seed), seed_before)
        self.assertEqual(self.path_state(link), link_before)
        self.assertEqual(self.dir_state(parent), dir_before)

        target = parent / "missing-target-canary.db"
        dangling = parent / "dangling-link-canary.db"
        os.symlink(target, dangling)
        dangling_before = self.path_state(dangling)
        dir_before = self.dir_state(parent)
        hidden_dangling = [
            "dangling-link-canary",
            "missing-target-canary",
            str(seed),
        ]

        self.assert_read_rejected(dangling, "dangling symlink", hidden_dangling)
        self.assertFalse(os.path.lexists(target), "read created symlink target")
        self.assertEqual(self.path_state(dangling), dangling_before)
        self.assertEqual(self.dir_state(parent), dir_before)

        self.assert_ask_rejected(dangling, "dangling symlink save", hidden_dangling)
        self.assertFalse(os.path.lexists(target), "save created symlink target")
        self.assertEqual(self.path_state(dangling), dangling_before)
        self.assertEqual(self.dir_state(parent), dir_before)
        self.assertEqual(self.path_state(seed), seed_before)

    def test_parent_symlink_components_rejected(self):
        base = self.private_dir(self.root / "parent-symlink")
        real = self.private_dir(base / "real")
        nested = self.private_dir(real / "nested")
        seed = self.seed_db(nested, "seed.db")
        immediate = base / "immediate-link-canary"
        ancestor = base / "ancestor-link-canary"
        os.symlink(nested, immediate)
        os.symlink(real, ancestor)

        seed_before = self.path_state(seed)
        nested_before = self.dir_state(nested)
        real_before = self.dir_state(real)
        base_before = self.dir_state(base)
        immediate_before = self.path_state(immediate)
        ancestor_before = self.path_state(ancestor)

        def assert_tree_unchanged(phase):
            self.assertEqual(self.path_state(seed), seed_before, phase)
            self.assertEqual(self.dir_state(nested), nested_before, phase)
            self.assertEqual(self.dir_state(real), real_before, phase)
            self.assertEqual(self.dir_state(base), base_before, phase)
            self.assertEqual(self.path_state(immediate), immediate_before, phase)
            self.assertEqual(self.path_state(ancestor), ancestor_before, phase)

        cases = (
            (
                immediate / "seed.db",
                "immediate parent symlink",
                ["immediate-link-canary", str(seed)],
            ),
            (
                ancestor / "nested" / "seed.db",
                "ancestor parent symlink",
                ["ancestor-link-canary", str(seed)],
            ),
        )
        for path, label, hidden in cases:
            with self.subTest(component=label):
                self.assert_read_rejected(path, label, hidden)
                assert_tree_unchanged(f"{label} read")
                self.assert_ask_rejected(path, label, hidden)
                assert_tree_unchanged(f"{label} save")

        new_path = immediate / "new-canary.db"
        self.assert_ask_rejected(
            new_path,
            "parent symlink new file",
            ["immediate-link-canary", "new-canary"],
        )
        self.assertFalse(
            os.path.lexists(nested / "new-canary.db"),
            "save through a parent symlink created a file",
        )
        assert_tree_unchanged("parent symlink new file")

    def test_hardlink_rejected_without_target_changes(self):
        parent = self.private_dir(self.root / "hardlink")
        seed = self.seed_db(parent, "seed.db")
        alias = parent / "hardlink-canary.db"
        os.link(seed, alias)
        self.assertEqual(os.lstat(seed).st_nlink, 2)
        self.assertEqual(os.lstat(alias).st_nlink, 2)

        seed_before = self.path_state(seed)
        alias_before = self.path_state(alias)
        dir_before = self.dir_state(parent)
        hidden = ["hardlink-canary", str(seed)]

        def assert_unchanged(phase):
            self.assertEqual(self.path_state(seed), seed_before, phase)
            self.assertEqual(self.path_state(alias), alias_before, phase)
            self.assertEqual(self.dir_state(parent), dir_before, phase)

        for path, label in (
            (alias, "hardlink alias"),
            (seed, "hardlinked primary name"),
        ):
            with self.subTest(entry=label, operation="read"):
                self.assert_read_rejected(path, f"{label} read", hidden)
                assert_unchanged(f"{label} read")
            with self.subTest(entry=label, operation="save"):
                self.assert_ask_rejected(path, f"{label} save", hidden)
                assert_unchanged(f"{label} save")
        self.assertEqual(os.lstat(seed).st_nlink, 2)
        self.assertEqual(os.lstat(alias).st_nlink, 2)

    def test_fifo_rejected_without_blocking_or_mutation(self):
        parent = self.private_dir(self.root / "fifo")
        fifo = parent / "fifo-canary-token.db"
        os.mkfifo(fifo, 0o600)
        fifo.chmod(0o600)
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))

        before = self.path_state(fifo)
        dir_before = self.dir_state(parent)
        hidden = ["fifo-canary-token"]

        self.assert_read_rejected(fifo, "fifo read", hidden)
        self.assertEqual(self.path_state(fifo), before)
        self.assertEqual(self.dir_state(parent), dir_before)

        self.assert_ask_rejected(fifo, "fifo save", hidden)
        self.assertTrue(stat.S_ISFIFO(os.lstat(fifo).st_mode))
        self.assertEqual(self.path_state(fifo), before)
        self.assertEqual(self.dir_state(parent), dir_before)

    def test_unsafe_file_modes_rejected_without_repair(self):
        parent = self.private_dir(self.root / "unsafe-file-mode")
        seed = self.seed_db(parent, "seed.db")
        for mode in (0o640, 0o604, 0o700):
            with self.subTest(mode=oct(mode)):
                seed.chmod(mode)
                before = self.path_state(seed)
                dir_before = self.dir_state(parent)
                self.assertEqual(stat.S_IMODE(os.lstat(seed).st_mode), mode)
                hidden = [seed.name]

                self.assert_read_rejected(seed, f"file mode {oct(mode)} read", hidden)
                self.assertEqual(self.path_state(seed), before)
                self.assertEqual(self.dir_state(parent), dir_before)

                self.assert_ask_rejected(seed, f"file mode {oct(mode)} save", hidden)
                self.assertEqual(self.path_state(seed), before)
                self.assertEqual(self.dir_state(parent), dir_before)

    def test_unsafe_parent_modes_rejected_without_repair(self):
        parent = self.private_dir(self.root / "unsafe-parent-mode")
        seed = self.seed_db(parent, "seed.db")
        for index, mode in enumerate((0o770, 0o707), 1):
            with self.subTest(mode=oct(mode)):
                parent.chmod(mode)
                dir_before = self.dir_state(parent)
                seed_before = self.path_state(seed)
                self.assertEqual(stat.S_IMODE(os.lstat(parent).st_mode), mode)

                self.assert_read_rejected(seed, f"parent mode {oct(mode)} read")
                self.assertEqual(self.dir_state(parent), dir_before)
                self.assertEqual(self.path_state(seed), seed_before)

                self.assert_ask_rejected(seed, f"parent mode {oct(mode)} save")
                self.assertEqual(self.dir_state(parent), dir_before)
                self.assertEqual(self.path_state(seed), seed_before)

                new_path = parent / f"new-canary-{index}.db"
                self.assert_ask_rejected(
                    new_path,
                    f"parent mode {oct(mode)} new save",
                    [f"new-canary-{index}"],
                )
                self.assertFalse(
                    os.path.lexists(new_path),
                    "save in an unsafe parent created a file",
                )
                self.assertEqual(self.dir_state(parent), dir_before)
                self.assertEqual(self.path_state(seed), seed_before)

    def test_uri_and_memory_paths_rejected_without_creation(self):
        marker = "uri-memory-canary"
        target_dir = self.private_dir(self.root / "uri-targets")
        seed_parent = self.private_dir(self.root / "uri-existing")
        seed = self.seed_db(seed_parent, "seed.db")
        seed_before = self.path_state(seed)
        target_dir_before = self.dir_state(target_dir)
        seed_parent_before = self.dir_state(seed_parent)
        root_before = self.dir_state(self.root)

        absent = target_dir / f"absent-{marker}.db"
        relative_literal = self.root / f"relative-{marker}.db"
        variants = (
            (":memory:", [], []),
            (f"file:{seed}", [str(seed)], [marker]),
            (f"file://{seed}", [str(seed)], [marker]),
            (f"file:{absent}", [str(absent)], [marker]),
            ("file::memory:?cache=shared", [":memory:"], [marker]),
            (
                f"file:relative-{marker}.db?mode=rwc",
                [str(relative_literal), f"file:relative-{marker}.db?mode=rwc"],
                [marker],
            ),
        )
        for raw, forbidden, extra in variants:
            with self.subTest(path=raw):
                hidden = [marker, *forbidden, *extra]
                self.assert_read_rejected(raw, f"URI path {raw}", hidden)
                self.assertEqual(self.path_state(seed), seed_before)
                self.assertFalse(os.path.lexists(absent))
                self.assertFalse(os.path.lexists(relative_literal))
                self.assertFalse(os.path.lexists(self.root / ":memory:"))
                self.assertFalse(os.path.lexists(self.root / raw))

                self.assert_ask_rejected(raw, f"URI path {raw} save", hidden)
                self.assertEqual(self.path_state(seed), seed_before)
                self.assertFalse(os.path.lexists(absent))
                self.assertFalse(os.path.lexists(relative_literal))
                self.assertFalse(os.path.lexists(self.root / ":memory:"))
                self.assertFalse(os.path.lexists(self.root / raw))
                self.assertEqual(self.dir_state(target_dir), target_dir_before)
                self.assertEqual(self.dir_state(seed_parent), seed_parent_before)

        self.assertEqual(self.dir_state(self.root), root_before)
        self.assertEqual(self.dir_state(target_dir), target_dir_before)
        self.assertEqual(self.dir_state(seed_parent), seed_parent_before)
        self.assertEqual(self.path_state(seed), seed_before)

    def assert_reserved_absent(self, db, label, forbidden=()):
        parent = self.private_dir(Path(db).parent)
        before = self.dir_state(parent)
        self.assertFalse(os.path.lexists(db))
        hidden = [*forbidden, Path(db).name]

        self.assert_read_rejected(db, label, hidden)
        self.assertFalse(os.path.lexists(db), f"{label}: read created the DB")
        self.assertEqual(self.dir_state(parent), before)

        self.assert_ask_rejected(db, label, hidden)
        self.assertFalse(os.path.lexists(db), f"{label}: save created the DB")
        for suffix in SIDECARS:
            self.assertFalse(
                os.path.lexists(str(db) + suffix),
                f"{label}: save created a sidecar",
            )
        self.assertEqual(self.dir_state(parent), before)

    def test_reserved_go_default_session_file_rejected(self):
        marker = "reserved-canary"
        xdg_parent = self.private_dir(self.root / "xdg-data" / "term-llm")
        default_db = xdg_parent / "sessions.db"
        self.assert_reserved_absent(default_db, "XDG default reserved filename")

        custom_parent = self.private_dir(self.root / marker / "term-llm")
        custom_db = custom_parent / "sessions.db"
        self.assert_reserved_absent(custom_db, "custom reserved filename", [marker])

        seed = self.seed_db(custom_parent, "seed-safe.db")
        os.replace(seed, custom_db)
        before = self.path_state(custom_db)
        dir_before = self.dir_state(custom_parent)
        hidden = [marker, custom_db.name]

        self.assert_read_rejected(custom_db, "existing reserved read", hidden)
        self.assertEqual(self.path_state(custom_db), before)
        self.assertEqual(self.dir_state(custom_parent), dir_before)

        self.assert_ask_rejected(custom_db, "existing reserved save", hidden)
        self.assertEqual(self.path_state(custom_db), before)
        self.assertEqual(self.dir_state(custom_parent), dir_before)

    def test_missing_parents_not_created(self):
        base = self.private_dir(self.root / "missing-parents")
        missing = base / "missing-parent-canary" / "nested-canary"
        db = missing / "sessions.db"
        before = self.dir_state(base)

        self.assertFalse(os.path.lexists(base / "missing-parent-canary"))
        self.assert_read_rejected(
            db, "missing parent read", ["missing-parent-canary", "nested-canary"]
        )
        self.assertFalse(os.path.lexists(base / "missing-parent-canary"))
        self.assertEqual(self.dir_state(base), before)

        self.assert_ask_rejected(
            db, "missing parent save", ["missing-parent-canary", "nested-canary"]
        )
        self.assertFalse(os.path.lexists(base / "missing-parent-canary"))
        self.assertEqual(self.dir_state(base), before)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
