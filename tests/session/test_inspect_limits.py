#!/usr/bin/env python3
"""Blood-only regression for scoped Go v87 inspection limits.

Run with: python3 -B tests/session/test_inspect_limits.py /path/to/term-llm
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from session_inspect_fixture import create_v87


ROW_LIMIT = 4096
TEXT_LIMIT = 16 * 1024
MARKER_LIMIT = 64
WIRE_LIMIT = 8 * 1024 * 1024
GENERIC = b"term-llm: session storage unavailable\n"
CONTROL = ("The control question.", "The control answer.")
NAMES = {
    1: "OrchardControl",
    2: "ExactlyAtLimits",
    3: "TooManyRows",
    4: "TooMuchRowText",
    5: "TooManyMarkers",
    6: "TooMuchVisibleOutput",
    7: "DuplicateSequence",
    8: "InvalidTurnIndex",
    9: "TooMuchUserText",
}
REJECTED = {
    3: "4097 physical rows",
    4: "16385 joined UTF-8 bytes in one row",
    5: "65 tool call markers in one row",
    6: "more than 8 MiB of visible data within local row limits",
    7: "duplicate stored sequence",
    8: "negative turn index",
    9: "16385 joined UTF-8 bytes of authored user text",
}


def session_id(number):
    return f"20261201-120000-{number:016x}"


def text_parts(*texts):
    return [{"Type": "text", "Text": text} for text in texts]


def call_parts(count):
    return [
        {"Type": "tool_call", "ToolCall": {"Name": f"lookup_{i}", "ID": f"call_{i}"}}
        for i in range(count)
    ]


def add_messages(db, number, rows):
    # Leave the Go text index empty on inspection-only rows: the display source
    # is the authored parts, and the large fixture need not duplicate it in FTS.
    db.executemany(
        "INSERT INTO messages(session_id, sequence, turn_index, role, parts, text_content) "
        "VALUES (?, ?, 0, ?, ?, ?)",
        (
            (session_id(number), seq, role, json.dumps(parts, ensure_ascii=False), indexed)
            for seq, (role, parts, indexed) in enumerate(rows)
        ),
    )


def seed_limits(path):
    create_v87(path)
    prefix = ("user", text_parts("A visible first message."), None)
    short_reply = ("assistant", text_parts("A short visible message."), None)
    # Non-ASCII distinguishes UTF-8 bytes from characters. Neither fragment is
    # oversized by itself; the newline joining the fragments also counts.
    fragment = "café " * 2730 + "ab"
    exact_text = f"{fragment}\nx"
    assert len(exact_text.encode()) == TEXT_LIMIT
    assert len(f"{fragment}\nxy".encode()) == TEXT_LIMIT + 1
    # Individually legal rows whose text alone fills the wire budget before any
    # envelope overhead. Only this selected inspection reply is too large.
    full_text = "wide " * (TEXT_LIMIT // 5) + "wide"[:TEXT_LIMIT % 5]
    assert len(full_text) == TEXT_LIMIT and WIRE_LIMIT % TEXT_LIMIT == 0
    wide_reply = ("assistant", text_parts(full_text), None)

    with closing(sqlite3.connect(path)) as db, db:
        db.executemany(
            "INSERT INTO sessions(id, number, name, provider, model, mode, status) "
            "VALUES (?, ?, ?, 'synthetic', 'offline', 'chat', ?)",
            ((session_id(n), n, name, "complete" if n == 1 else "interrupted")
             for n, name in NAMES.items()),
        )
        add_messages(db, 1, [(role, text_parts(text), text)
                             for role, text in zip(("user", "assistant"), CONTROL)])
        add_messages(db, 2, [("user", text_parts(fragment, "x"), None),
                             ("assistant", call_parts(MARKER_LIMIT), None)]
                     + [short_reply] * (ROW_LIMIT - 2))
        add_messages(db, 3, [prefix] + [short_reply] * ROW_LIMIT)
        add_messages(db, 4, [prefix, ("assistant", text_parts(fragment, "xy"), None)])
        add_messages(db, 5, [prefix, ("assistant", call_parts(MARKER_LIMIT + 1), None)])
        add_messages(db, 6, [prefix] + [wide_reply] * (WIRE_LIMIT // TEXT_LIMIT))
        add_messages(db, 9, [("user", text_parts(fragment, "xy"), None), short_reply])
        for number in (7, 8):
            add_messages(db, number, [prefix, short_reply])
        # A malformed snapshot can retain the index name without uniqueness.
        db.execute("DROP INDEX idx_messages_session_sequence")
        db.execute("CREATE INDEX idx_messages_session_sequence ON messages(session_id, sequence)")
        db.execute("UPDATE messages SET sequence=0 WHERE session_id=? AND sequence=1",
                   (session_id(7),))
        db.execute("UPDATE messages SET turn_index=-1 WHERE session_id=? AND sequence=1",
                   (session_id(8),))
    path.chmod(0o600)


def assert_rejected(run, root, number, label):
    operand = f"#{number}"
    dest = root / f"rejected-{number}.md"
    assert not dest.exists(), label
    for argv in [("show", operand), ("show", "--json", operand),
                 ("export", operand, str(dest))]:
        result = run(*argv)
        assert result.returncode == 1, (label, argv[0], result.returncode)
        assert result.stdout == b"", (label, argv[0], "partial stdout", len(result.stdout))
        assert result.stderr == GENERIC, (label, argv[0], result.stderr[:200])
        assert not dest.exists() and not dest.is_symlink(), (label, "export created")


def assert_full_page(run):
    listing = run("list", "--limit", "100")
    assert listing.returncode == 0, listing.stderr[:200]
    rows = listing.stdout.decode().splitlines()
    assert len(rows) == 100, len(rows)
    assert [line.split()[1] for line in rows] == [session_id(n) for n in range(100, 0, -1)]
    assert all(line.split()[0] == f"#{n}" for n, line in zip(range(100, 0, -1), rows))
    assert all(f"Page {n:03d}" in line for n, line in zip(range(97, 0, -1), rows[3:]))
    # One late marker fits the per-row wire share and must reach the redactor.
    assert rows[0].endswith("turns=1 [redacted]"), rows[0]
    assert rows[1].endswith("turns=1 (untitled)"), rows[1]
    assert b"Never show this preview prefix" not in listing.stdout
    assert b"a42-synthetic-late-key" not in listing.stdout
    # The 12 KiB secret-bearing preview also redacts when the smaller request
    # gives it enough wire space; the ordinary long prompt still has a preview.
    narrow = run("list", "--limit", "3")
    assert narrow.returncode == 0, narrow.stderr[:200]
    rows = narrow.stdout.decode().splitlines()
    assert rows[1].endswith("turns=1 [redacted]"), rows[1]
    assert "turns=1 Ordinary prompt 098" in rows[2], rows[2]
    assert b"Never show this preview prefix" not in narrow.stdout
    assert b"a42-synthetic-late-key" not in narrow.stdout


def seed_full_page(path):
    create_v87(path)
    with closing(sqlite3.connect(path)) as db, db:
        for n in range(1, 101):
            db.execute(
                "INSERT INTO sessions(id, number, name, provider, model, mode, status, updated_at) "
                "VALUES (?, ?, ?, 'synthetic', 'offline', 'chat', 'interrupted', '2026-01-02 03:04:05')",
                (session_id(n), n, f"Page {n:03d}" if n < 98 else ""),
            )
            if n in (99, 100):
                text = ("Never show this preview prefix " + "word " * (1600 if n == 100 else 2400)
                        + "\nAPI_KEY=a42-synthetic-late-key")
            else:
                text = f"Ordinary prompt {n:03d} " + "word " * 2400
            add_messages(db, n, [("user", text_parts(text), text)])


def exercise(exe, root):
    env = {"LC_ALL": "C"}
    for key, leaf in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                      ("XDG_CACHE_HOME", "cache"), ("XDG_RUNTIME_DIR", "runtime"),
                      ("TMPDIR", "tmp")):
        folder = root / leaf
        folder.mkdir(mode=0o700)
        env[key] = str(folder)
    config = root / "config" / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("{}\n", encoding="utf-8")
    env["TERM_LLM_CONFIG"] = str(config)
    db = root / "limits.db"
    seed_limits(db)

    def run(*args):
        return subprocess.run(
            [exe, "sessions", "--session-db", str(db), *args], cwd=root, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
        )

    listed = run("list")
    assert listed.returncode == 0, listed.stderr[:200]
    for name in NAMES.values():
        assert name.encode() in listed.stdout, ("missing from list", name)

    exact = run("show", "--json", "#2")
    assert exact.returncode == 0, exact.stderr[:200]
    messages = json.loads(exact.stdout)["messages"]
    assert len(messages) == ROW_LIMIT and messages[-1]["sequence"] == ROW_LIMIT - 1
    content = messages[0]["text_content"]
    assert len(content.encode()) == TEXT_LIMIT and content.endswith("\nx")
    assert len(messages[1]["tool_summaries"]) == MARKER_LIMIT

    for number, label in REJECTED.items():
        assert_rejected(run, root, number, label)

    control = run("show", "--json", "#1")
    assert control.returncode == 0, control.stderr[:200]
    detail = json.loads(control.stdout)
    assert detail["session"]["id"] == session_id(1)
    assert tuple(m["text_content"] for m in detail["messages"]) == CONTROL
    dest = root / "control.md"
    exported = run("export", "#1", str(dest))
    assert exported.returncode == 0, exported.stderr[:200]
    text = dest.read_text(encoding="utf-8")
    assert text.index(CONTROL[0]) < text.index(CONTROL[1])

    db = root / "full-page.db"
    seed_full_page(db)
    assert_full_page(run)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} /path/to/term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="a42-limits-") as temp:
        exercise(exe, Path(temp).resolve())
    print("OK: Go v87 inspection bounds fail without partial output or creating exports")


if __name__ == "__main__":
    main()
