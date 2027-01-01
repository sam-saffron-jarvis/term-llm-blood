#!/usr/bin/env python3
"""V2 session-store shape gate: python3 -B tests/chat/test_session_save_shape.py ./term-llm.

Hand-built disposable SQLite stores pin the v2 header/schema gate: a v2 header
without the canonical names table, wrong or extra v2 objects/DDL, and a v1
header with the v2 names table are refused for reads and writes. A canonical
v2 store stays readable, appendable, and able to create another unnamed
session. Refusal checks compare metadata and SHA-256 digests, never raw bytes.
"""

import hashlib
import json
import re
import sqlite3
import stat
import sys
import unittest
from contextlib import closing
from pathlib import Path

from chatgpt_driver import GPT


SQLITE_MAGIC = b"SQLite format 3\x00"
BLOOD_MARKER = 0x424C4453
SIDECARS = ("-journal", "-wal", "-shm")

SESSION_TABLE_SESSIONS = (
    "CREATE TABLE blood_sessions(number INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, "
    "mode TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
)
SESSION_TABLE_TURNS = (
    "CREATE TABLE blood_turns(session_number INTEGER NOT NULL REFERENCES blood_sessions(number), "
    "seq INTEGER NOT NULL, model TEXT NOT NULL, user_text TEXT NOT NULL, "
    "assistant_text TEXT NOT NULL, tools_json TEXT NOT NULL, PRIMARY KEY(session_number,seq))"
)
SESSION_TABLE_NAMES = (
    "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY REFERENCES blood_sessions(number), "
    "name TEXT NOT NULL)"
)

V2_OBJECTS = frozenset({
    ("table", "blood_sessions", "blood_sessions", SESSION_TABLE_SESSIONS),
    ("table", "blood_turns", "blood_turns", SESSION_TABLE_TURNS),
    ("index", "sqlite_autoindex_blood_sessions_1", "blood_sessions", None),
    ("index", "sqlite_autoindex_blood_turns_1", "blood_turns", None),
    ("table", "blood_session_names", "blood_session_names", SESSION_TABLE_NAMES),
})

MODEL = "gpt-6.2-sol-medium"
VALID_NAME = "Aster Notes 26"
SEED_ID_1 = "20260203-040506-0123456789abcdef"
SEED_ID_2 = "20260203-040508-fedcba9876543210"
SEED_CREATED_1 = "2000-01-01T00:00:00.000Z"
SEED_UPDATED_1 = "2000-01-01T00:00:01.000Z"
SEED_CREATED_2 = "2000-01-01T00:00:02.000Z"
SEED_UPDATED_2 = "2000-01-01T00:00:03.000Z"
SEED_PROMPT_1 = "SEED-V2-ORCHARD-PROMPT-1"
SEED_REPLY_1 = "SEED-V2-ORCHARD-REPLY-1"
SEED_PROMPT_2 = "SEED-V2-HARBOR-PROMPT-2"
SEED_REPLY_2 = "SEED-V2-HARBOR-REPLY-2"
V2_APPEND_PROMPT = "APPEND-V2-PROMPT-3"
V2_APPEND_REPLY = "APPEND-V2-REPLY-3"
V2_NEW_PROMPT = "NEW-V2-SESSION-PROMPT-4"
V2_NEW_REPLY = "NEW-V2-SESSION-REPLY-4"

SESSION_ROW = re.compile(r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b")
SESSION_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{16}$")
ID_RE = re.compile(rb"\b\d{8}-\d{6}-[0-9a-f]{16}\b")

FORBIDDEN_DIAGNOSTICS = (
    b"sqlite_", b"sqlite error", b"no such table", b"syntax error",
    b"file is not a database", b"disk image is malformed",
    b"file is encrypted", b"unable to open database", b"disk i/o error",
    b"traceback", b"exception",
)


def header_u32(data, offset):
    return int.from_bytes(data[offset:offset + 4], "big")


def safe_preview(data, limit=200):
    """Escaped, bounded debug text; never raw file/DB bytes."""
    return ascii(bytes(data[:limit]))


def header_summary(path):
    with path.open("rb") as handle:
        header = handle.read(100)
    if len(header) != 100:
        raise AssertionError(f"fixture header is {len(header)} bytes, expected 100")
    return {
        "magic": header[:16] == SQLITE_MAGIC,
        "page_format": (header[18], header[19]),
        "user_version": header_u32(header, 60),
        "application_id": header_u32(header, 68),
    }


def file_state(path):
    st = path.lstat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "regular": stat.S_ISREG(st.st_mode),
        "symlink": path.is_symlink(),
        "mode": stat.S_IMODE(st.st_mode),
        "size": st.st_size,
        "inode": st.st_ino,
        "nlink": st.st_nlink,
        "sha256": digest,
        "entries": tuple(sorted(entry.name for entry in path.parent.iterdir())),
    }


def store_schema(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master").fetchall()
    return frozenset(rows)


def write_store(path, *, version, names_ddl=None, seed_names=False, extra_sql=(), post_sql=()):
    """Create a small private store with a chosen schema/version shape."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        journal = conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        if not journal or str(journal[0]).lower() != "delete":
            raise AssertionError("fixture journal_mode is not delete")
        conn.execute(SESSION_TABLE_SESSIONS)
        conn.execute(SESSION_TABLE_TURNS)
        if names_ddl is not None:
            conn.execute(names_ddl)
        for statement in extra_sql:
            conn.execute(statement)
        conn.executemany(
            "INSERT INTO blood_sessions(number,id,mode,provider,model,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                (1, SEED_ID_1, "ask", "chatgpt", MODEL, SEED_CREATED_1, SEED_UPDATED_1),
                (2, SEED_ID_2, "chat", "chatgpt", MODEL, SEED_CREATED_2, SEED_UPDATED_2),
            ],
        )
        conn.executemany(
            "INSERT INTO blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) "
            "VALUES (?,?,?,?,?,?)",
            [
                (1, 1, MODEL, SEED_PROMPT_1, SEED_REPLY_1, "[]"),
                (2, 1, MODEL, SEED_PROMPT_2, SEED_REPLY_2, "[]"),
            ],
        )
        if seed_names:
            conn.execute(
                "INSERT INTO blood_session_names(number,name) VALUES (?,?)",
                (1, VALID_NAME),
            )
        for statement in post_sql:
            conn.execute(statement)
        conn.execute(f"PRAGMA application_id = {BLOOD_MARKER}")
        conn.execute(f"PRAGMA user_version = {int(version)}")
    finally:
        conn.close()
    for suffix in SIDECARS:
        leftover = Path(str(path) + suffix)
        if leftover.exists():
            leftover.unlink()
    path.chmod(0o600)


class SaveShapeTests(unittest.TestCase):
    def prepare_fixture(self, fixture):
        for name in (".data", ".cache", ".state"):
            path = fixture.root / name
            path.mkdir(mode=0o700, exist_ok=True)
            path.chmod(0o700)
        fixture.env.update({
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "XDG_DATA_HOME": str(fixture.root / ".data"),
            "XDG_CACHE_HOME": str(fixture.root / ".cache"),
            "XDG_STATE_HOME": str(fixture.root / ".state"),
        })
        fixture.turns = []

    def make_db_dir(self, fixture):
        directory = fixture.root / "stores"
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        return directory

    def read_commands(self, db):
        return (
            ("list", ("--session-db", str(db), "sessions", "list")),
            ("show", ("--session-db", str(db), "sessions", "show", "1")),
            ("show-json", ("--session-db", str(db), "sessions", "show", "--json", "1")),
            ("search", ("--session-db", str(db), "sessions", "search", "ORCHARD-PROMPT")),
        )

    def read_ok(self, fixture, db, *args):
        traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))
        result = fixture.run("--session-db", db, "sessions", *args)
        self.assertEqual(
            result.returncode, 0,
            f"sessions {' '.join(args)} exited {result.returncode}; "
            f"stderr={safe_preview(result.stderr)}",
        )
        self.assertEqual(
            len(result.stderr), 0,
            f"sessions {' '.join(args)} wrote stderr={safe_preview(result.stderr)}",
        )
        self.assertEqual(
            (fixture.gets, len(fixture.headers), len(fixture.requests)), traffic,
            f"sessions {' '.join(args)} contacted the provider",
        )
        return result.stdout.decode("utf-8")

    def assert_fixture_header(self, path, version, label):
        summary = header_summary(path)
        self.assertTrue(summary["magic"], f"{label}: fixture lacks SQLite magic")
        self.assertEqual(summary["page_format"], (1, 1), f"{label}: fixture page format")
        self.assertEqual(summary["user_version"], version, f"{label}: fixture user_version")
        self.assertEqual(summary["application_id"], BLOOD_MARKER, f"{label}: fixture application id")
        self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o600, f"{label}: fixture mode")

    def assert_no_sidecars(self, path, label):
        for suffix in SIDECARS:
            sidecar = Path(str(path) + suffix)
            self.assertFalse(sidecar.exists(), f"{label}: sidecar {suffix} appeared")

    def assert_unchanged(self, path, before, label):
        self.assertFalse(path.is_symlink(), f"{label}: store became a symlink")
        self.assertTrue(path.is_file(), f"{label}: store disappeared")
        after = file_state(path)
        self.assertEqual(after, before, f"{label}: refused operation changed the store")
        self.assert_no_sidecars(path, label)

    def assert_refused_read(self, proc, label, canaries, fixture, db):
        self.assertEqual(
            proc.returncode, 1,
            f"{label}: rejected read returned exit {proc.returncode}; "
            f"stderr={safe_preview(proc.stderr)}",
        )
        self.assertEqual(
            len(proc.stdout), 0,
            f"{label}: rejected read emitted {len(proc.stdout)} stdout bytes",
        )
        self.assertTrue(proc.stderr.strip(), f"{label}: missing diagnostic")
        self.assertLessEqual(len(proc.stderr), 512, f"{label}: diagnostic exceeds 512 bytes")
        self.assertFalse(b"\x00" in proc.stderr, f"{label}: diagnostic contains NUL")
        lower = proc.stderr.lower()
        self.assertFalse(b"session storage is disabled" in lower, f"{label}: storage reported disabled")
        self.assertTrue(
            b"session storage unavailable" in lower,
            f"{label}: unexpected diagnostic {safe_preview(proc.stderr)}",
        )
        for token in FORBIDDEN_DIAGNOSTICS:
            self.assertFalse(token in lower, f"{label}: raw storage diagnostic leaked")
        for category in (b"session not found", b"no sessions found", b"no results found"):
            self.assertFalse(
                category in lower,
                f"{label}: rejected store reported as {category.decode('ascii')}",
            )
        for needle in (*canaries, str(fixture.root).encode("utf-8"), str(db).encode("utf-8")):
            self.assertFalse(needle in proc.stderr, f"{label}: diagnostic leaked data")

    def assert_refused_write(self, proc, fixture, db, before, prompt, reply, prior, label):
        self.assertEqual(
            proc.returncode, 0,
            f"{label}: ask exited {proc.returncode}; stderr={safe_preview(proc.stderr)}",
        )
        expected = (reply + "\n\n").encode("utf-8")
        self.assertEqual(
            len(proc.stdout), len(expected),
            f"{label}: refused save changed normal output length",
        )
        self.assertTrue(proc.stdout == expected, f"{label}: refused save changed normal output")
        lines = [line for line in proc.stderr.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"{label}: expected one warning line, got {len(lines)}")
        self.assertTrue(proc.stderr.startswith(b"warning: session "), f"{label}: missing session warning")
        self.assertLessEqual(len(proc.stderr), 512, f"{label}: warning exceeds 512 bytes")
        self.assertFalse(b"\x00" in proc.stderr, f"{label}: warning contains NUL")
        self.assertFalse(b"warning" in proc.stdout.lower(), f"{label}: warning written to stdout")
        self.assertIsNone(ID_RE.search(proc.stdout), f"{label}: session id announced on stdout")
        lower = proc.stderr.lower()
        for token in FORBIDDEN_DIAGNOSTICS:
            self.assertFalse(token in lower, f"{label}: raw storage diagnostic leaked")
        for needle in (prompt.encode("utf-8"), reply.encode("utf-8"),
                       str(fixture.root).encode("utf-8"), str(db).encode("utf-8")):
            self.assertFalse(needle in proc.stderr, f"{label}: warning leaked path or text")
        self.assertEqual(
            len(fixture.requests), prior + 1,
            f"{label}: refused save retried or skipped inference",
        )
        self.assert_unchanged(db, before, f"{label}/write")

    def test_invalid_v2_shapes_are_refused_for_reads_and_writes(self):
        with GPT() as fixture:
            self.prepare_fixture(fixture)
            db_dir = self.make_db_dir(fixture)
            cases = []

            def add(label, **kwargs):
                path = db_dir / (label + ".db")
                write_store(path, **kwargs)
                self.assert_fixture_header(path, kwargs.get("version", 2), label)
                schema = store_schema(path)
                table_sql = {
                    name: sql for kind, name, table, sql in schema if kind == "table"
                }
                if label == "v2-missing-names":
                    self.assertNotIn("blood_session_names", table_sql, label)
                elif label == "v2-extra-table":
                    self.assertEqual(
                        table_sql.get("blood_session_names"), SESSION_TABLE_NAMES, label
                    )
                    self.assertIn("surprise", table_sql, label)
                elif label.startswith("v2-wrong-names-ddl"):
                    self.assertIn("blood_session_names", table_sql, label)
                    self.assertNotEqual(
                        table_sql.get("blood_session_names"), SESSION_TABLE_NAMES, label
                    )
                elif label == "v2-missing-turns":
                    self.assertNotIn("blood_turns", table_sql, label)
                    self.assertEqual(
                        table_sql.get("blood_session_names"), SESSION_TABLE_NAMES, label
                    )
                elif label == "v1-with-names":
                    self.assertEqual(
                        table_sql.get("blood_session_names"), SESSION_TABLE_NAMES, label
                    )
                self.assert_no_sidecars(path, label)
                cases.append((label, path))

            add("v2-missing-names", version=2, names_ddl=None, seed_names=False)
            add(
                "v2-extra-table", version=2, names_ddl=SESSION_TABLE_NAMES, seed_names=True,
                extra_sql=("CREATE TABLE surprise(x)",),
            )
            add(
                "v2-wrong-names-ddl-nofk", version=2, seed_names=True,
                names_ddl=(
                    "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY, "
                    "name TEXT NOT NULL)"
                ),
            )
            add(
                "v2-wrong-names-ddl-nullable", version=2, seed_names=True,
                names_ddl=(
                    "CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY "
                    "REFERENCES blood_sessions(number), name TEXT)"
                ),
            )
            add(
                "v2-missing-turns", version=2, names_ddl=SESSION_TABLE_NAMES, seed_names=True,
                post_sql=("DROP TABLE blood_turns",),
            )
            add("v1-with-names", version=1, names_ddl=SESSION_TABLE_NAMES, seed_names=True)

            canaries = (
                SEED_PROMPT_1.encode("utf-8"),
                SEED_REPLY_1.encode("utf-8"),
                SEED_PROMPT_2.encode("utf-8"),
                SEED_REPLY_2.encode("utf-8"),
            )
            for label, db in cases:
                before = file_state(db)
                for command, args in self.read_commands(db):
                    with self.subTest(case=label, command=command):
                        traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))
                        proc = fixture.run(*args)
                        self.assert_refused_read(proc, f"{label}/{command}", canaries, fixture, db)
                        self.assertEqual(
                            (fixture.gets, len(fixture.headers), len(fixture.requests)), traffic,
                            f"{label}/{command}: rejected read contacted the provider",
                        )
                with self.subTest(case=label, after="reads"):
                    self.assert_unchanged(db, before, f"{label}/reads")

                prompt = f"WRITE-PROMPT-{label}"
                reply = f"WRITE-REPLY-{label}"
                fixture.turns.append(reply)
                prior = len(fixture.requests)
                with self.subTest(case=label, command="ask"):
                    proc = fixture.run("ask", "--session-db", db, prompt)
                    self.assert_refused_write(
                        proc, fixture, db, before, prompt, reply, prior, label
                    )

    def test_valid_v2_store_is_readable_and_writable(self):
        with GPT() as fixture:
            self.prepare_fixture(fixture)
            db_dir = self.make_db_dir(fixture)
            db = db_dir / "valid-v2.db"
            write_store(db, version=2, names_ddl=SESSION_TABLE_NAMES, seed_names=True)
            self.assert_fixture_header(db, 2, "valid-v2")
            self.assertEqual(store_schema(db), V2_OBJECTS, "valid-v2 fixture schema is not canonical")
            self.assert_no_sidecars(db, "valid-v2 fixture")

            # Fresh processes read the named and unnamed rows without inference.
            listing = self.read_ok(fixture, db, "list")
            rows = {
                int(number): session_id
                for number, session_id in SESSION_ROW.findall(listing)
            }
            self.assertEqual(rows, {1: SEED_ID_1, 2: SEED_ID_2}, listing)
            lines = {}
            for line in listing.splitlines():
                match = re.match(r"#([1-9][0-9]*)\b", line)
                if match:
                    lines[int(match.group(1))] = line
            self.assertEqual(set(lines), {1, 2}, listing)
            self.assertIn(VALID_NAME, lines[1])
            self.assertIn(SEED_PROMPT_2, lines[2])
            self.assertNotIn(VALID_NAME, lines[2])

            detail1 = json.loads(self.read_ok(fixture, db, "show", "--json", "#1"))
            meta1 = detail1["session"]
            self.assertEqual(meta1["number"], 1)
            self.assertEqual(meta1["id"], SEED_ID_1)
            self.assertEqual(meta1["mode"], "ask")
            self.assertEqual(meta1["provider"], "chatgpt")
            self.assertEqual(meta1["model"], MODEL)
            self.assertEqual(meta1["created_at"], SEED_CREATED_1)
            self.assertEqual(meta1["updated_at"], SEED_UPDATED_1)
            self.assertEqual(meta1["user_turns"], 1)
            self.assertEqual(meta1["status"], "complete")
            self.assertEqual(meta1.get("name"), VALID_NAME)
            self.assertEqual(
                [
                    (m["role"], m["sequence"], m["turn_index"], m["text_content"], m["parts"])
                    for m in detail1["messages"]
                ],
                [
                    ("user", 0, 1, SEED_PROMPT_1, []),
                    ("assistant", 1, 1, SEED_REPLY_1, []),
                ],
            )

            text1 = self.read_ok(fixture, db, "show", "#1")
            text1_lines = text1.splitlines()
            self.assertIn(f"Session: {SEED_ID_1}", text1_lines)
            self.assertIn(f"Name: {VALID_NAME}", text1_lines)
            self.assertIn("Provider: chatgpt", text1_lines)
            self.assertIn(f"Model: {MODEL}", text1_lines)
            self.assertIn("Mode: ask", text1_lines)
            self.assertIn(f"user: {SEED_PROMPT_1}", text1_lines)
            self.assertIn(f"assistant: {SEED_REPLY_1}", text1_lines)

            detail2 = json.loads(self.read_ok(fixture, db, "show", "--json", "#2"))
            meta2 = detail2["session"]
            self.assertEqual(meta2["number"], 2)
            self.assertEqual(meta2["id"], SEED_ID_2)
            self.assertEqual(meta2["mode"], "chat")
            self.assertEqual(meta2["provider"], "chatgpt")
            self.assertEqual(meta2["model"], MODEL)
            self.assertEqual(meta2["created_at"], SEED_CREATED_2)
            self.assertEqual(meta2["updated_at"], SEED_UPDATED_2)
            self.assertEqual(meta2["user_turns"], 1)
            self.assertEqual(meta2["status"], "complete")
            self.assertEqual(meta2.get("name", ""), "")
            self.assertEqual(
                [(m["role"], m["text_content"]) for m in detail2["messages"]],
                [("user", SEED_PROMPT_2), ("assistant", SEED_REPLY_2)],
            )
            text2 = self.read_ok(fixture, db, "show", "#2")
            text2_lines = text2.splitlines()
            self.assertIn(f"Session: {SEED_ID_2}", text2_lines)
            self.assertFalse(
                any(line.startswith("Name:") for line in text2_lines),
                "unnamed session printed a Name line",
            )
            self.assertIn(f"user: {SEED_PROMPT_2}", text2_lines)
            self.assertIn(f"assistant: {SEED_REPLY_2}", text2_lines)

            orchard = self.read_ok(fixture, db, "search", "ORCHARD-PROMPT")
            self.assertEqual(SESSION_ROW.findall(orchard), [("1", SEED_ID_1)])
            self.assertIn(SEED_PROMPT_1, orchard)
            harbor = self.read_ok(fixture, db, "search", "harbor-prompt")
            self.assertEqual(SESSION_ROW.findall(harbor), [("2", SEED_ID_2)])
            self.assertIn(SEED_PROMPT_2, harbor)
            self.assertEqual(
                self.read_ok(fixture, db, "search", VALID_NAME.lower()),
                "No results found.\n",
                "session name was searched as dialogue",
            )

            # A normal append into the verified v2 store keeps v2 and its name.
            fixture.turns.append(V2_APPEND_REPLY)
            prior = len(fixture.requests)
            appended = fixture.run(
                "ask", "--session-db", db, f"--resume={SEED_ID_1}", V2_APPEND_PROMPT
            )
            self.assertEqual(
                appended.returncode, 0,
                f"append ask exited {appended.returncode}; stderr={safe_preview(appended.stderr)}",
            )
            expected_append = (V2_APPEND_REPLY + "\n\n").encode("utf-8")
            self.assertEqual(len(appended.stdout), len(expected_append), "append stdout length")
            self.assertTrue(appended.stdout == expected_append, "append stdout changed")
            self.assertEqual(
                len(appended.stderr), 0, f"append stderr={safe_preview(appended.stderr)}"
            )
            self.assertEqual(
                len(fixture.requests), prior + 1, "append ask did not issue one inference"
            )
            wire = json.dumps(fixture.requests[-1], ensure_ascii=False)
            for text in (SEED_PROMPT_1, SEED_REPLY_1, V2_APPEND_PROMPT):
                self.assertIn(text, wire)

            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("PRAGMA application_id").fetchone(), (BLOOD_MARKER,))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (2,))
                schema = frozenset(
                    conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master").fetchall()
                )
                names_after_append = conn.execute(
                    "SELECT number,name FROM blood_session_names ORDER BY number"
                ).fetchall()
                sessions_after_append = conn.execute(
                    "SELECT number,id,mode,provider,model,created_at,updated_at "
                    "FROM blood_sessions ORDER BY number"
                ).fetchall()
                turns_after_append = conn.execute(
                    "SELECT session_number,seq,model,user_text,assistant_text,tools_json "
                    "FROM blood_turns ORDER BY session_number,seq"
                ).fetchall()
            self.assertEqual(schema, V2_OBJECTS, "append changed the v2 schema")
            self.assertEqual(names_after_append, [(1, VALID_NAME)], "append changed the name row")
            self.assertEqual(len(sessions_after_append), 2)
            self.assertEqual(
                sessions_after_append[0][:6],
                (1, SEED_ID_1, "ask", "chatgpt", MODEL, SEED_CREATED_1),
            )
            self.assertGreater(
                sessions_after_append[0][6], SEED_UPDATED_1,
                "append did not advance the session recency timestamp",
            )
            self.assertEqual(
                sessions_after_append[1],
                (2, SEED_ID_2, "chat", "chatgpt", MODEL, SEED_CREATED_2, SEED_UPDATED_2),
            )
            self.assertEqual(
                turns_after_append,
                [
                    (1, 1, MODEL, SEED_PROMPT_1, SEED_REPLY_1, "[]"),
                    (1, 2, MODEL, V2_APPEND_PROMPT, V2_APPEND_REPLY, "[]"),
                    (2, 1, MODEL, SEED_PROMPT_2, SEED_REPLY_2, "[]"),
                ],
            )
            self.assert_no_sidecars(db, "valid-v2 after append")

            detail_after = json.loads(self.read_ok(fixture, db, "show", "--json", SEED_ID_1))
            self.assertEqual(detail_after["session"].get("name"), VALID_NAME)
            self.assertEqual(detail_after["session"]["user_turns"], 2)
            self.assertEqual(
                [
                    (m["role"], m["sequence"], m["turn_index"], m["text_content"])
                    for m in detail_after["messages"]
                ],
                [
                    ("user", 0, 1, SEED_PROMPT_1),
                    ("assistant", 1, 1, SEED_REPLY_1),
                    ("user", 2, 2, V2_APPEND_PROMPT),
                    ("assistant", 3, 2, V2_APPEND_REPLY),
                ],
            )
            text_after = self.read_ok(fixture, db, "show", SEED_ID_1)
            self.assertIn(f"Name: {VALID_NAME}", text_after.splitlines())
            self.assertIn(f"user: {V2_APPEND_PROMPT}", text_after.splitlines())
            self.assertIn(f"assistant: {V2_APPEND_REPLY}", text_after.splitlines())

            # Creating another unnamed session in the same v2 store also works.
            fixture.turns.append(V2_NEW_REPLY)
            prior = len(fixture.requests)
            created = fixture.run("ask", "--session-db", db, V2_NEW_PROMPT)
            self.assertEqual(
                created.returncode, 0,
                f"new-session ask exited {created.returncode}; "
                f"stderr={safe_preview(created.stderr)}",
            )
            expected_new = (V2_NEW_REPLY + "\n\n").encode("utf-8")
            self.assertEqual(len(created.stdout), len(expected_new), "new-session stdout length")
            self.assertTrue(created.stdout == expected_new, "new-session stdout changed")
            self.assertEqual(
                len(created.stderr), 0, f"new-session stderr={safe_preview(created.stderr)}"
            )
            self.assertEqual(
                len(fixture.requests), prior + 1,
                "new-session ask did not issue one inference",
            )

            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
                self.assertEqual(conn.execute("PRAGMA application_id").fetchone(), (BLOOD_MARKER,))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (2,))
                schema = frozenset(
                    conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master").fetchall()
                )
                names_after_new = conn.execute(
                    "SELECT number,name FROM blood_session_names ORDER BY number"
                ).fetchall()
                sessions_after_new = conn.execute(
                    "SELECT number,id,mode,provider,model,created_at,updated_at "
                    "FROM blood_sessions ORDER BY number"
                ).fetchall()
                turns_after_new = conn.execute(
                    "SELECT session_number,seq,model,user_text,assistant_text,tools_json "
                    "FROM blood_turns ORDER BY session_number,seq"
                ).fetchall()
            self.assertEqual(schema, V2_OBJECTS, "new session changed the v2 schema")
            self.assertEqual(names_after_new, [(1, VALID_NAME)], "new session altered name rows")
            self.assertEqual(len(sessions_after_new), 3)
            self.assertEqual(sessions_after_new[:2], sessions_after_append)
            new_row = sessions_after_new[2]
            self.assertEqual(new_row[0], 3)
            self.assertRegex(new_row[1], SESSION_ID)
            self.assertEqual(new_row[2:5], ("ask", "chatgpt", MODEL))
            for stamp in new_row[5:7]:
                self.assertIsInstance(stamp, str)
                self.assertTrue(20 <= len(stamp) <= 32 and stamp.endswith("Z"), "new timestamp")
            self.assertEqual(
                turns_after_new,
                [
                    (1, 1, MODEL, SEED_PROMPT_1, SEED_REPLY_1, "[]"),
                    (1, 2, MODEL, V2_APPEND_PROMPT, V2_APPEND_REPLY, "[]"),
                    (2, 1, MODEL, SEED_PROMPT_2, SEED_REPLY_2, "[]"),
                    (3, 1, MODEL, V2_NEW_PROMPT, V2_NEW_REPLY, "[]"),
                ],
            )
            self.assert_no_sidecars(db, "valid-v2 after new session")

            listing_after = self.read_ok(fixture, db, "list")
            rows_after = {
                int(number): session_id
                for number, session_id in SESSION_ROW.findall(listing_after)
            }
            self.assertEqual(
                rows_after, {1: SEED_ID_1, 2: SEED_ID_2, 3: new_row[1]}
            )
            lines_after = {}
            for line in listing_after.splitlines():
                match = re.match(r"#([1-9][0-9]*)\b", line)
                if match:
                    lines_after[int(match.group(1))] = line
            self.assertIn(VALID_NAME, lines_after[1])
            self.assertIn(V2_NEW_PROMPT, lines_after[3])
            self.assertNotIn(VALID_NAME, lines_after[3])

            detail3 = json.loads(self.read_ok(fixture, db, "show", "--json", "#3"))
            meta3 = detail3["session"]
            self.assertEqual(meta3["number"], 3)
            self.assertEqual(meta3["id"], new_row[1])
            self.assertEqual(meta3["mode"], "ask")
            self.assertEqual(meta3["provider"], "chatgpt")
            self.assertEqual(meta3["model"], MODEL)
            self.assertEqual(meta3["user_turns"], 1)
            self.assertEqual(meta3["status"], "complete")
            self.assertEqual(meta3.get("name", ""), "")
            self.assertEqual(
                [(m["role"], m["text_content"]) for m in detail3["messages"]],
                [("user", V2_NEW_PROMPT), ("assistant", V2_NEW_REPLY)],
            )
            text3 = self.read_ok(fixture, db, "show", "#3")
            self.assertFalse(
                any(line.startswith("Name:") for line in text3.splitlines()),
                "unnamed new session printed a Name line",
            )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"usage: python3 -B {sys.argv[0]} ./term-llm [unittest options]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
