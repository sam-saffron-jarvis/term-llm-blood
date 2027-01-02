#!/usr/bin/env python3
"""Foreign, Go-shaped, empty, corrupt, and version-incompatible session stores.

Run: python3 -B tests/session/test_history_foreign.py ./term-llm
"""

import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from chatgpt_driver import GPT


PROMPT = "Summarize latency."
ANSWER = "HELLO-GPT"
QUERY_CANARY = "QUERY-ECHO-CANARY-5b2f"
SQLITE_MAGIC = b"SQLite format 3\x00"
BLOOD_MARKER = 0x424C4453
SIDECARS = ("-journal", "-wal", "-shm")
ID_RE = re.compile(rb"\b\d{8}-\d{6}-[0-9a-f]{16}\b")
BINARY = None

FOREIGN_CANARY = "FOREIGN-BODY-CANARY-9c3a"
GO_USER_CANARY = "GO-SHAPED-USER-CANARY-0a7e"
GO_ASSISTANT_CANARY = "GO-SHAPED-ASSISTANT-CANARY-7c1d"
GO_ID = "20260102-030405-0123456789abcdef"
RANDOM_CANARY = "CORRUPT-RANDOM-CANARY-4d8e"

GO_SCHEMA = """
CREATE TABLE sessions (
    created_by TEXT NOT NULL DEFAULT '',
    id TEXT PRIMARY KEY,
    number INTEGER,
    name TEXT,
    summary TEXT,
    generated_short_title TEXT,
    generated_long_title TEXT,
    title_source TEXT,
    title_generated_at TIMESTAMP,
    title_basis_msg_seq INTEGER DEFAULT 0,
    title_skipped_at TIMESTAMP,
    provider TEXT NOT NULL,
    provider_key TEXT,
    model TEXT NOT NULL,
    model_policy TEXT,
    reasoning_effort TEXT,
    reasoning_mode TEXT,
    mode TEXT DEFAULT 'chat',
    approval_mode TEXT,
    origin TEXT DEFAULT 'tui',
    agent TEXT,
    cwd TEXT,
    worktree_dir TEXT,
    project_id TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_user_message_at TIMESTAMP,
    last_message_at TIMESTAMP,
    archived BOOLEAN DEFAULT FALSE,
    pinned BOOLEAN DEFAULT FALSE,
    pin_order INTEGER,
    parent_id TEXT REFERENCES sessions(id),
    search BOOLEAN DEFAULT FALSE,
    tools TEXT,
    mcp TEXT,
    user_turns INTEGER DEFAULT 0,
    llm_turns INTEGER DEFAULT 0,
    tool_calls INTEGER DEFAULT 0,
    input_tokens INTEGER DEFAULT 0,
    cached_input_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    last_total_tokens INTEGER DEFAULT 0,
    last_context_window INTEGER NOT NULL DEFAULT 0,
    last_message_count INTEGER DEFAULT 0,
    message_count INTEGER DEFAULT 0,
    status TEXT DEFAULT 'active',
    tags TEXT,
    goal TEXT,
    share TEXT,
    compaction_seq INTEGER DEFAULT -1,
    compaction_count INTEGER DEFAULT 0,
    transcript_rev INTEGER NOT NULL DEFAULT 0,
    cache_routing_id TEXT NOT NULL DEFAULT '',
    active_ms INTEGER NOT NULL DEFAULT 0,
    active_turns INTEGER NOT NULL DEFAULT 0,
    turn_started_at INTEGER,
    turn_active_base_ms INTEGER NOT NULL DEFAULT 0,
    turn_active_fence INTEGER NOT NULL DEFAULT 0,
    has_active_time INTEGER NOT NULL DEFAULT 0,
    last_model_selection TEXT NOT NULL DEFAULT ''
);
CREATE TABLE messages (
    author_id TEXT NOT NULL DEFAULT '',
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool', 'developer', 'event')),
    parts TEXT NOT NULL,
    text_content TEXT,
    duration_ms INTEGER,
    turn_index INTEGER DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sequence INTEGER NOT NULL,
    compaction_tail BOOLEAN DEFAULT FALSE,
    client_message_id TEXT NOT NULL DEFAULT '',
    response_id TEXT NOT NULL DEFAULT '',
    assistant_segment_ordinal INTEGER NOT NULL DEFAULT -1,
    segment_start_sequence INTEGER NOT NULL DEFAULT 0,
    segment_end_sequence INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_messages_session_id ON messages(session_id, sequence);
CREATE TABLE schema_version (version INTEGER NOT NULL);
INSERT INTO schema_version(version) VALUES (85);
INSERT INTO sessions (id, number, provider, model, mode, created_at, updated_at)
VALUES ('20260102-030405-0123456789abcdef', 1, 'chatgpt', 'gpt-6.2-sol-medium', 'ask',
        '2026-01-02 03:04:05', '2026-01-02 03:04:05');
INSERT INTO messages (session_id, role, parts, text_content, turn_index, created_at, sequence)
VALUES ('20260102-030405-0123456789abcdef', 'user',
        '[{"type":"text","text":"GO-SHAPED-USER-CANARY-0a7e"}]',
        'GO-SHAPED-USER-CANARY-0a7e', 1, '2026-01-02 03:04:05', 0),
       ('20260102-030405-0123456789abcdef', 'assistant',
        '[{"type":"text","text":"GO-SHAPED-ASSISTANT-CANARY-7c1d"}]',
        'GO-SHAPED-ASSISTANT-CANARY-7c1d', 1, '2026-01-02 03:04:06', 1);
"""


def header_u32(data, offset):
    return int.from_bytes(data[offset:offset + 4], "big")


def snapshot(path):
    st = path.lstat()
    return {
        "bytes": path.read_bytes(),
        "mode": stat.S_IMODE(st.st_mode),
        "size": st.st_size,
        "inode": st.st_ino,
        "nlink": st.st_nlink,
        "entries": tuple(sorted(p.name for p in path.parent.iterdir())),
    }


def build_sqlite(path, script, *, pragmas=(), journal=None):
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        if journal is not None:
            row = conn.execute(f"PRAGMA journal_mode={journal}").fetchone()
            if not row or str(row[0]).lower() != journal:
                raise AssertionError(f"fixture journal_mode={row!r} != {journal!r}")
        conn.executescript(script)
        for pragma in pragmas:
            conn.execute(pragma)
        if journal == "wal":
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        conn.close()
    for suffix in SIDECARS:
        leftover = Path(str(path) + suffix)
        if leftover.exists():
            leftover.unlink()
    path.chmod(0o600)


def make_foreign(path):
    build_sqlite(
        path,
        f"CREATE TABLE memos (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n"
        f"INSERT INTO memos(body) VALUES ('{FOREIGN_CANARY}');\n",
        pragmas=("PRAGMA application_id = 305419896", "PRAGMA user_version = 7"),
    )
    data = path.read_bytes()
    if (data[:16] != SQLITE_MAGIC or data[18:20] != b"\x01\x01" or
            header_u32(data, 60) != 7 or header_u32(data, 68) != 305419896):
        raise AssertionError("foreign fixture is not a plain foreign SQLite file")


def make_go_shaped(path):
    build_sqlite(path, GO_SCHEMA, journal="wal")
    data = path.read_bytes()
    if data[:16] != SQLITE_MAGIC or data[18:20] != b"\x02\x02" or header_u32(data, 68) != 0:
        raise AssertionError("go-shaped fixture is not a WAL SQLite database")


def make_empty(path):
    path.write_bytes(b"")
    path.chmod(0o600)


def make_corrupt_random(path):
    path.write_bytes(RANDOM_CANARY.encode("ascii") + b"\x00\x01\x02\x03" * 24)
    path.chmod(0o600)
    if path.read_bytes()[:16] == SQLITE_MAGIC:
        raise AssertionError("corrupt fixture unexpectedly has SQLite magic")


def make_corrupt_header(path):
    path.write_bytes(SQLITE_MAGIC + b"\x10\x00\x01\x01\x00\x00")
    path.chmod(0o600)


class ForeignSessionStoreTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.assertIsNotNone(BINARY, "invoke with ./term-llm after the test path")
        self.tmp = tempfile.TemporaryDirectory(prefix="blood-foreign-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.root.chmod(0o700)
        self.cwd = self.make_dir("cwd")
        home = self.make_dir("home")
        xdg = self.make_dir("xdg")
        for part in ("config", "data", "cache", "state"):
            (xdg / part).mkdir(mode=0o700)
            (xdg / part).chmod(0o700)
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg / "config"),
            "XDG_DATA_HOME": str(xdg / "data"),
            "XDG_CACHE_HOME": str(xdg / "cache"),
            "XDG_STATE_HOME": str(xdg / "state"),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "TERM": "xterm-256color",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "BLOOD_BASE_URL": "http://127.0.0.1:1/v1",
        }

    def make_dir(self, name):
        path = self.root / name
        path.mkdir(mode=0o700)
        path.chmod(0o700)
        return path

    def isolate_fixture(self, fixture):
        fixture.env.update({
            f"XDG_{kind.upper()}_HOME": str(fixture.root / f".{kind}")
            for kind in ("data", "cache", "state")
        })

    def make_corrupt_magic(self, path):
        scratch = self.make_dir("scratch-" + path.stem)
        base = scratch / "base.db"
        make_foreign(base)
        data = bytearray(base.read_bytes())
        data[0:1] = b"X"
        path.write_bytes(bytes(data))
        path.chmod(0o600)

    def invalid_fixtures(self):
        builders = (
            ("foreign", make_foreign, [FOREIGN_CANARY]),
            ("go-shaped", make_go_shaped, [GO_USER_CANARY, GO_ASSISTANT_CANARY, GO_ID]),
            ("empty", make_empty, []),
            ("corrupt-random", make_corrupt_random, [RANDOM_CANARY]),
            ("corrupt-header", make_corrupt_header, []),
            ("corrupt-magic", self.make_corrupt_magic, [FOREIGN_CANARY]),
        )
        cases = []
        for label, build, canaries in builders:
            directory = self.make_dir("invalid-" + label)
            path = directory / (label + ".db")
            build(path)
            before = snapshot(path)
            self.assertEqual(before["mode"], 0o600, label)
            self.assertEqual(before["entries"], (path.name,), label)
            if label == "empty":
                self.assertEqual(before["bytes"], b"", label)
            cases.append((label, path, [item.encode("ascii") for item in canaries], before))
        return cases

    def read_commands(self, db):
        return (
            ("list", ("--session-db", str(db), "sessions", "list")),
            ("show", ("--session-db", str(db), "sessions", "show", "1")),
            ("show-json", ("--session-db", str(db), "sessions", "show", "--json", "1")),
            ("search", ("--session-db", str(db), "sessions", "search", QUERY_CANARY)),
        )

    def run_cli(self, *args):
        try:
            return subprocess.run(
                [str(BINARY), *map(str, args)],
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"CLI timed out: {args!r}")

    def assert_clean_diagnostics(self, stderr, canaries, label):
        self.assertTrue(stderr.strip(), f"{label}: missing diagnostic")
        self.assertLessEqual(len(stderr), 512, f"{label}: unbounded diagnostic")
        self.assertNotIn(b"\x00", stderr, label)
        lower = stderr.lower()
        self.assertNotIn(b"session storage is disabled", lower, label)
        for token in (
            b"sqlite_", b"sqlite error", b"no such table", b"syntax error",
            b"file is not a database", b"disk image is malformed",
            b"file is encrypted", b"unable to open database", b"disk i/o error",
            b"traceback", b"exception",
        ):
            self.assertNotIn(token, lower, f"{label}: raw storage error leaked")
        for needle in (str(self.root).encode(), QUERY_CANARY.encode(), *canaries):
            self.assertNotIn(needle, stderr, f"{label}: leaked {needle!r}")

    def assert_rejected(self, label, args, canaries=()):
        proc = self.run_cli(*args)
        self.assertEqual(
            proc.returncode, 1,
            f"{label}: expected exit 1, got {proc.returncode}; stderr={proc.stderr!r}",
        )
        self.assertEqual(proc.stdout, b"", f"{label}: transcript written for rejected store")
        self.assert_clean_diagnostics(proc.stderr, canaries, label)
        lower = proc.stderr.lower()
        for category in (b"session not found", b"no sessions found", b"no results found"):
            self.assertNotIn(category, lower, f"{label}: rejected store reported as {category!r}")
        return proc

    def assert_unchanged(self, path, before, label):
        self.assertFalse(path.is_symlink(), f"{label}: store became a symlink")
        self.assertTrue(path.is_file(), f"{label}: store disappeared")
        self.assertTrue(stat.S_ISREG(path.lstat().st_mode), f"{label}: store not regular")
        self.assertEqual(snapshot(path), before, f"{label}: bytes/mode/entries changed")
        for suffix in SIDECARS:
            self.assertFalse(
                Path(str(path) + suffix).exists(), f"{label}: sidecar {suffix} appeared"
            )

    def assert_go_header(self, path):
        st = path.lstat()
        data = path.read_bytes()
        self.assertTrue(stat.S_ISREG(st.st_mode), path)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600, path)
        self.assertGreaterEqual(len(data), 100, path)
        self.assertEqual(data[:16], SQLITE_MAGIC, path)
        self.assertEqual(data[18:20], b"\x02\x02", path)
        self.assertEqual(header_u32(data, 60), 0, path)
        self.assertEqual(header_u32(data, 68), 0, path)

    def assert_no_fixture_leak(self, proc, fixture, label):
        diagnostics = proc.stdout + proc.stderr
        self.assertNotIn(fixture.token.encode(), diagnostics, f"{label}: credential leaked")
        self.assertNotIn(str(fixture.config).encode(), diagnostics, f"{label}: config path leaked")

    def assert_session_warning(self, proc, fixture, canaries, label):
        lines = [line for line in proc.stderr.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"{label}: expected one warning line: {proc.stderr!r}")
        self.assertTrue(proc.stderr.startswith(b"warning: session "), f"{label}: {proc.stderr!r}")
        self.assertNotIn(b"warning", proc.stdout.lower(), label)
        self.assertIsNone(ID_RE.search(proc.stdout), f"{label}: session id announced on stdout")
        self.assert_clean_diagnostics(proc.stderr, canaries, label)
        self.assert_no_fixture_leak(proc, fixture, label)

    def run_ask(self, fixture, db, prompt=PROMPT):
        fixture.turns.append(ANSWER)
        return fixture.run("ask", "--session-db", db, prompt)

    def test_invalid_files_are_rejected_without_transcript_or_mutation(self):
        for label, db, canaries, before in self.invalid_fixtures():
            for command, args in self.read_commands(db):
                with self.subTest(case=label, command=command):
                    self.assert_rejected(f"{label}/{command}", args, canaries)
            with self.subTest(case=label, after="reads"):
                self.assert_unchanged(db, before, label)

    def test_successful_opt_in_ask_on_invalid_store_warns_and_preserves_file(self):
        cases = self.invalid_fixtures()
        valid_dir = self.make_dir("valid-ask")
        valid = valid_dir / "valid.db"
        with GPT() as fixture:
            self.isolate_fixture(fixture)
            baseline = self.run_ask(fixture, valid)
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            self.assertEqual(baseline.stdout, f"{ANSWER}\n\n".encode("ascii"), baseline.stdout)
            self.assertNotIn(b"warning: session", baseline.stderr.lower(), baseline.stderr)
            self.assertEqual(len(fixture.requests), 1, "baseline ask did not complete once")
            self.assert_no_fixture_leak(baseline, fixture, "baseline")
            self.assert_go_header(valid)
            self.assertEqual(sorted(p.name for p in valid_dir.iterdir()), [valid.name])

            for label, db, canaries, before in cases:
                with self.subTest(case=label):
                    prior = len(fixture.requests)
                    proc = self.run_ask(fixture, db)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(
                        proc.stdout, baseline.stdout,
                        f"{label}: save failure changed ask completion output",
                    )
                    self.assertEqual(
                        len(fixture.requests), prior + 1,
                        f"{label}: save failure retried or skipped completion",
                    )
                    self.assert_session_warning(proc, fixture, canaries, f"ask {label}")
                    self.assert_unchanged(db, before, f"ask {label}")

    def test_copied_blood_store_rejections_leave_originals_untouched(self):
        original_dir = self.make_dir("original")
        original = original_dir / "original.db"
        with GPT() as fixture:
            self.isolate_fixture(fixture)
            baseline = self.run_ask(fixture, original)
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            self.assertEqual(baseline.stdout, f"{ANSWER}\n\n".encode("ascii"), baseline.stdout)
            self.assertNotIn(b"warning: session", baseline.stderr.lower(), baseline.stderr)
            self.assertEqual(len(fixture.requests), 1, "baseline ask did not complete once")
            self.assert_no_fixture_leak(baseline, fixture, "baseline")
            self.assert_go_header(original)
            original_before = snapshot(original)
            self.assertEqual(original_before["entries"], (original.name,))
            original_data = original_before["bytes"]

            copies = []

            def check_header(path, version=0, marker=0):
                data = path.read_bytes()
                self.assertGreaterEqual(len(data), 100, path)
                self.assertEqual(data[:16], SQLITE_MAGIC, path)
                self.assertEqual(data[18:20], b"\x02\x02", path)
                self.assertEqual(header_u32(data, 60), version, path)
                self.assertEqual(header_u32(data, 68), marker, path)

            def register(name, build, check):
                directory = self.make_dir("copy-" + name)
                path = directory / (name + ".db")
                build(path)
                path.chmod(0o600)
                check(path)
                before = snapshot(path)
                self.assertEqual(before["mode"], 0o600, name)
                self.assertEqual(before["entries"], (path.name,), name)
                copies.append((name, path, before))

            def patched(offset, value):
                def build(path):
                    data = bytearray(original_data)
                    data[offset:offset + 4] = value.to_bytes(4, "big")
                    path.write_bytes(bytes(data))
                return build

            def sql_copy(statements):
                def build(path):
                    path.write_bytes(original_data)
                    conn = sqlite3.connect(str(path), isolation_level=None)
                    try:
                        for statement in statements:
                            conn.execute(statement)
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                    finally:
                        conn.close()
                    for suffix in SIDECARS:
                        leftover = Path(str(path) + suffix)
                        if leftover.exists():
                            leftover.unlink()
                return build

            register("future-go-v99", sql_copy(["UPDATE schema_version SET version = 99"]),
                     lambda path: check_header(path))
            register("nonzero-user-version", patched(60, 2),
                     lambda path: check_header(path, version=2))
            register("wrong-marker", patched(68, 0x12345678),
                     lambda path: check_header(path, marker=0x12345678))
            register("extra-view",
                     sql_copy(["CREATE VIEW surprise_view AS SELECT 1 AS x"]),
                     lambda path: check_header(path))
            register("extra-trigger",
                     sql_copy(["CREATE TRIGGER surprise_trigger AFTER INSERT ON sessions "
                               "BEGIN SELECT 1; END"]),
                     lambda path: check_header(path))
            register("missing-table", sql_copy(["DROP TABLE messages"]),
                     lambda path: check_header(path))

            def build_truncated(path):
                path.write_bytes(original_data[:512])

            def check_truncated(path):
                self.assertEqual(path.stat().st_size, 512, path)
                check_header(path)

            register("truncated", build_truncated, check_truncated)

            canaries = [PROMPT.encode("ascii"), ANSWER.encode("ascii")]
            for name, db, before in copies:
                for command, args in self.read_commands(db):
                    with self.subTest(copy=name, command=command):
                        self.assert_rejected(f"{name}/{command}", args, canaries)
                with self.subTest(copy=name, after="reads"):
                    self.assert_unchanged(db, before, f"{name} reads")
                prior = len(fixture.requests)
                proc = self.run_ask(fixture, db)
                with self.subTest(copy=name, command="ask"):
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(
                        proc.stdout, baseline.stdout,
                        f"{name}: save failure changed ask completion output",
                    )
                    self.assertEqual(
                        len(fixture.requests), prior + 1,
                        f"{name}: save failure retried or skipped completion",
                    )
                    self.assert_session_warning(proc, fixture, canaries, f"ask {name}")
                    self.assert_unchanged(db, before, f"ask {name}")

            with self.subTest(after="copies"):
                self.assert_unchanged(original, original_before, "original")
                self.assertEqual(sorted(p.name for p in original_dir.iterdir()), [original.name])

            listing = self.run_cli("--session-db", str(original), "sessions", "list")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertEqual(listing.stderr, b"", listing.stderr)
            self.assertIn(PROMPT.encode("ascii"), listing.stdout, listing.stdout)
            ids = ID_RE.findall(listing.stdout)
            self.assertEqual(len(ids), 1, listing.stdout)
            shown = self.run_cli(
                "--session-db", str(original), "sessions", "show", ids[0].decode("ascii")
            )
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertEqual(shown.stderr, b"", shown.stderr)
            self.assertIn(b"Session: " + ids[0], shown.stdout)
            self.assertIn(PROMPT.encode("ascii"), shown.stdout)
            self.assertIn(ANSWER.encode("ascii"), shown.stdout)
            user_at = shown.stdout.find(b"user:")
            assistant_at = shown.stdout.find(b"assistant:")
            self.assertGreaterEqual(user_at, 0, shown.stdout)
            self.assertGreater(assistant_at, user_at, shown.stdout)
            self.assert_unchanged(original, original_before, "original after reads")

    def test_go_store_allows_extra_noncanonical_tables_and_their_triggers(self):
        store_dir = self.make_dir("extra-tables")
        db = store_dir / "sessions.db"
        with GPT() as fixture:
            self.isolate_fixture(fixture)
            first = self.run_ask(fixture, db)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertNotIn(b"warning: session", first.stderr.lower(), first.stderr)
            self.assert_go_header(db)

            conn = sqlite3.connect(str(db), isolation_level=None)
            try:
                conn.executescript(
                    """
                    CREATE TABLE session_workers (
                        child_session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                        coordinator_session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        task TEXT NOT NULL,
                        status TEXT NOT NULL
                    );
                    CREATE INDEX idx_session_workers_status ON session_workers(status);
                    CREATE TABLE session_worker_reports (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        child_session_id TEXT NOT NULL REFERENCES session_workers(child_session_id) ON DELETE CASCADE,
                        body TEXT NOT NULL
                    );
                    CREATE TRIGGER session_worker_reports_content_immutable
                    BEFORE UPDATE OF body ON session_worker_reports
                    BEGIN
                        SELECT RAISE(ABORT, 'worker report content is immutable');
                    END;
                    """
                )
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                conn.close()
            for suffix in SIDECARS:
                leftover = Path(str(db) + suffix)
                if leftover.exists():
                    leftover.unlink()

            checked = self.run_cli("db", "check", "sessions", str(db))
            self.assertEqual(checked.returncode, 0, checked.stderr)

            listing = self.run_cli("--session-db", str(db), "sessions", "list")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertEqual(listing.stderr, b"", listing.stderr)
            ids = ID_RE.findall(listing.stdout)
            self.assertEqual(len(ids), 1, listing.stdout)

            shown = self.run_cli("--session-db", str(db), "sessions", "show", ids[0].decode("ascii"))
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertIn(PROMPT.encode("ascii"), shown.stdout)

            second = self.run_ask(fixture, db)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertNotIn(b"warning: session", second.stderr.lower(), second.stderr)

            listing2 = self.run_cli("--session-db", str(db), "sessions", "list")
            self.assertEqual(listing2.returncode, 0, listing2.stderr)
            self.assertEqual(len(ID_RE.findall(listing2.stdout)), 2, listing2.stdout)

    def test_go_store_allows_large_message_parts_over_16mib(self):
        store_dir = self.make_dir("large-row")
        db = store_dir / "sessions.db"
        with GPT() as fixture:
            self.isolate_fixture(fixture)
            first = self.run_ask(fixture, db)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertNotIn(b"warning: session", first.stderr.lower(), first.stderr)

            big_parts = '[{"Type":"text","Text":"' + ("x" * (17 * 1024 * 1024)) + '"}]'
            conn = sqlite3.connect(str(db), isolation_level=None)
            try:
                conn.execute(
                    "INSERT INTO sessions(id, number, provider, provider_key, model, mode, origin, created_at, updated_at) "
                    "VALUES ('20260101-000000-0123456789abcdef', 99, 'openai', 'openai', 'gpt-test', 'chat', 'tui', "
                    "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO messages(session_id, role, parts, text_content, sequence, created_at) "
                    "VALUES ('20260101-000000-0123456789abcdef', 'user', ?, 'big', 0, '2026-01-01T00:00:00Z')",
                    (big_parts,),
                )
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                conn.close()
            for suffix in SIDECARS:
                leftover = Path(str(db) + suffix)
                if leftover.exists():
                    leftover.unlink()

            listing = self.run_cli("--session-db", str(db), "sessions", "list")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertEqual(len(ID_RE.findall(listing.stdout)), 2, listing.stdout)

            second = self.run_ask(fixture, db)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertNotIn(b"warning: session", second.stderr.lower(), second.stderr)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"usage: python3 -B {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
