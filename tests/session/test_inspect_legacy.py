#!/usr/bin/env python3
"""Blood-only private and Go v87 session inspection compatibility checks.

Run: python3 -B tests/session/test_inspect_legacy.py /absolute/path/to/term-llm
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from session_inspect_fixture import create_v87


TIME = "2026-01-02T03:04:05Z"
PRIVATE_ID = "20260102-030405-0101010101010101"
PAIR_ID = "20260102-030405-0202020202020202"
MIXED_ID = "20260102-030405-0303030303030303"
SENSITIVE = "password: PRIVATE-VISIBLE-CANARY"
QUESTION = "Compatibility question"
REPLY = "Second reply"
PAIR_RECEIPTS = ["first_receipt", "second_receipt", "first_receipt"]


def seed_private(path, version):
    # These declarations must match session_db.h verbatim, including spaces.
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(
            "PRAGMA application_id=0x424C4453;"
            f"PRAGMA user_version={version};"
            "CREATE TABLE blood_sessions(number INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, "
            "mode TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
            "CREATE TABLE blood_turns(session_number INTEGER NOT NULL REFERENCES blood_sessions(number), "
            "seq INTEGER NOT NULL, model TEXT NOT NULL, user_text TEXT NOT NULL, "
            "assistant_text TEXT NOT NULL, tools_json TEXT NOT NULL, PRIMARY KEY(session_number,seq));"
        )
        db.execute("INSERT INTO blood_sessions VALUES (1, ?, 'chat', 'chatgpt', 'fixture', ?, ?)",
                   (PRIVATE_ID, TIME, TIME))
        if version == 2:
            db.execute("CREATE TABLE blood_session_names(number INTEGER PRIMARY KEY REFERENCES blood_sessions(number), "
                       "name TEXT NOT NULL)")
            db.execute("INSERT INTO blood_session_names VALUES (1, 'Named private control')")
        db.executemany("INSERT INTO blood_turns VALUES (1, ?, 'fixture', ?, ?, ?)", [
            (2, "Another question", REPLY, "[]"),
            (1, QUESTION, SENSITIVE, '["private_receipt"]'),
        ])
    path.chmod(0o600)


def part(text):
    return {"Type": "text", "Text": text}


def seed_go(path):
    create_v87(path)
    with closing(sqlite3.connect(path)) as db:
        # Keep the WAL header mode of a Go snapshot, but close it checkpointed.
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        with db:
            db.executemany(
                "INSERT INTO sessions(id,number,name,provider,model,created_at,updated_at,status) "
                "VALUES (?,?,?,'chatgpt','fixture',?,?,'complete')",
                [(PAIR_ID, 2, "v87 pair with receipts", TIME, TIME),
                 (MIXED_ID, 3, "Mixed v87 transcript", TIME, TIME)],
            )
            db.execute("INSERT INTO metadata(key,value) VALUES (?,?)",
                       (f"blood.tools.{PAIR_ID}.1", json.dumps(PAIR_RECEIPTS)))
            # Deliberately not in sequence order; never trust the text_content cache.
            rows = [
                (PAIR_ID, 2, 9, "assistant", [part(SENSITIVE)], 0),
                (PAIR_ID, 0, 0, "system", [part("HIDDEN-PAIR-SYSTEM")], 0),
                (PAIR_ID, 1, 9, "user", [part(QUESTION)], 0),
                (MIXED_ID, 8, 4, "assistant", [part("Final actual reply")], 0),
                (MIXED_ID, 5, 4, "tool", [
                    {"Type": "tool_result", "ToolResult": {
                        "ID": "HIDDEN-CALL-ID", "Name": "lookup_fixture", "Content": "HIDDEN-RESULT",
                    }},
                    part("HIDDEN-TOOL-TEXT"),
                ], 0),
                (MIXED_ID, 4, 4, "assistant", [
                    {"Type": "tool_call", "ToolCall": {
                        "ID": "HIDDEN-CALL-ID", "Name": "lookup_fixture",
                        "Arguments": {"path": "HIDDEN-ARGUMENT"},
                    }},
                ], 0),
                (MIXED_ID, 7, 4, "assistant", [part("HIDDEN-COMPACTION")], 1),
                (MIXED_ID, 2, 4, "user", [part("Mixed actual question")], 0),
                (MIXED_ID, 0, 0, "system", [part("HIDDEN-SYSTEM")], 0),
                (MIXED_ID, 1, 0, "developer", [part("HIDDEN-DEVELOPER")], 0),
                (MIXED_ID, 3, 4, "assistant", [
                    part("Assistant <prelude>"),
                    {"Type": "reasoning", "Text": "HIDDEN-REASONING"},
                    part("Prelude continuation"),
                ], 0),
                (MIXED_ID, 6, 4, "event", [part("HIDDEN-EVENT")], 0),
            ]
            db.executemany(
                "INSERT INTO messages(session_id,sequence,turn_index,role,parts,text_content,compaction_tail) "
                "VALUES (?,?,?,?,?,'HIDDEN-CACHED-TEXT',?)",
                [(sid, seq, turn, role, json.dumps(parts), tail)
                 for sid, seq, turn, role, parts, tail in rows],
            )
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
    path.chmod(0o600)
    assert all(not Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm"))


def isolated_cli(binary, root):
    env = {"LC_ALL": "C.UTF-8", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        directory = root / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("{}\n", encoding="utf-8")
    env["TERM_LLM_CONFIG"] = str(config)

    def cli(db, *args, ok=True):
        result = subprocess.run(
            [str(binary), "sessions", "--session-db", str(db), *args],
            cwd=root, env=env, capture_output=True, encoding="utf-8", timeout=10,
        )
        assert (result.returncode == 0) == ok, (args, result.returncode, result.stderr)
        assert_safe(result.stdout + result.stderr)
        return result.stdout

    return cli


def assert_safe(text):
    assert "HIDDEN-" not in text, text
    assert "PRIVATE-VISIBLE-CANARY" not in text, text


def assert_order(text, fragments):
    pos = 0
    for fragment in fragments:
        found = text.find(fragment, pos)
        assert found >= 0, (fragment, text)
        pos = found + len(fragment)


def assert_meta(detail, number, sid, user_turns, name):
    session = detail["session"]
    assert session["number"] == number, session
    assert session["id"] == sid, session
    assert session["user_turns"] == user_turns, session
    assert session["status"] == "complete", session
    assert session.get("name") == name, session


def assert_legacy(cli, db, number, sid, name, turns):
    selector = f"#{number}"
    listing = cli(db, "list")
    assert f"#{number} {sid} chat/chatgpt turns={len(turns)} {name or QUESTION}" in listing, listing
    text = cli(db, "show", sid)
    detail = json.loads(cli(db, "show", "--json", selector))
    assert_meta(detail, number, sid, len(turns), name)
    messages = []
    display = [f"Session: {sid}"]
    dialogue = []
    for index, (user, tools, assistant) in enumerate(turns, start=1):
        for role, content in [("user", user), *[("tool", t) for t in tools], ("assistant", assistant)]:
            messages.append(dict(role=role, sequence=len(messages), turn_index=index,
                                 text_content=content, parts=[]))
            display.append(f"{role}: {content}\n")
        dialogue.extend([("User", user), ("Assistant", assistant)])
    assert detail["messages"] == messages, detail
    assert_order(text, display)
    md = db.with_suffix(".md")
    assert f"Exported {2 * len(turns)} messages" in cli(db, "export", selector, str(md))
    expected = "# Session Export\n\n" + "".join(f"## {role}\n\n{text}\n\n" for role, text in dialogue)
    assert md.read_text(encoding="utf-8") == expected
    cli(db, "export", selector, str(md), ok=False)
    assert md.read_text(encoding="utf-8") == expected


def assert_mixed(cli, db):
    text = cli(db, "show", "#3")
    detail = json.loads(cli(db, "show", "--json", MIXED_ID))
    assert_meta(detail, 3, MIXED_ID, 1, "Mixed v87 transcript")
    messages = detail["messages"]
    assert [(m["sequence"], m["turn_index"], m["role"], m["text_content"]) for m in messages] == [
        (2, 4, "user", "Mixed actual question"),
        (3, 4, "assistant", "Assistant <prelude>\nPrelude continuation"),
        (4, 4, "assistant", ""),
        (5, 4, "tool", ""),
        (8, 4, "assistant", "Final actual reply"),
    ], messages
    assert all(m["parts"] == [] for m in messages), messages
    for m in messages[2:4]:
        summaries = m["tool_summaries"]
        assert len(summaries) == 1 and "lookup_fixture" in summaries[0], summaries
    assert_order(text, [f"Session: {MIXED_ID}", "Status: complete", "Mixed actual question",
                        "Assistant <prelude>", "Prelude continuation", "lookup_fixture", "Final actual reply"])
    for suffix in ("md", "html"):
        output = db.parent / f"mixed.{suffix}"
        assert "Exported 3 messages" in cli(db, "export", "#3", str(output))
        rendered = output.read_text(encoding="utf-8")
        assert_safe(rendered)
        assert "lookup_fixture" not in rendered, rendered
        prelude = "Assistant <prelude>" if suffix == "md" else "Assistant &lt;prelude&gt;"
        assert_order(rendered, ["Mixed actual question", prelude, "Prelude continuation", "Final actual reply"])
        if suffix == "md":
            assert rendered.count("## User\n") == 1 and rendered.count("## Assistant\n") == 2, rendered
        else:
            assert "Content-Security-Policy" in rendered and "<prelude>" not in rendered, rendered
            assert rendered.count("<h2>User</h2>") == 1 and rendered.count("<h2>Assistant</h2>") == 2, rendered


def assert_unchanged(db, contents):
    assert db.read_bytes() == contents, db.name
    assert all(not Path(str(db) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")), db.name


def main(binary):
    with tempfile.TemporaryDirectory(prefix="blood-a42-legacy-") as work:
        root = Path(work).resolve()
        cli = isolated_cli(binary, root)
        for version in (1, 2):
            db = root / f"private-v{version}.db"
            seed_private(db, version)
            before = db.read_bytes()
            assert_legacy(cli, db, 1, PRIVATE_ID, None if version == 1 else "Named private control", [
                (QUESTION, ["private_receipt"], "[redacted]"),
                ("Another question", [], REPLY),
            ])
            assert_unchanged(db, before)

        db = root / "v87.db"
        seed_go(db)
        before = db.read_bytes()
        assert_legacy(cli, db, 2, PAIR_ID, "v87 pair with receipts", [
            (QUESTION, PAIR_RECEIPTS, "[redacted]"),
        ])
        assert_mixed(cli, db)
        assert_unchanged(db, before)

        # A snapshot's declared collation must not turn a case-variant key into
        # a receipt for the selected transcript.
        variant = root / "receipt-collation.db"
        variant.write_bytes(before)
        variant.chmod(0o600)
        with closing(sqlite3.connect(variant)) as conn, conn:
            conn.execute("DROP TABLE metadata")
            conn.execute("CREATE TABLE metadata(key TEXT COLLATE NOCASE PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO metadata VALUES (?,?)",
                         (f"Blood.tools.{PAIR_ID}.1", '["foreign_receipt"]'))
        detail = json.loads(cli(variant, "show", "--json", "#2"))
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"], detail
        assert [m["sequence"] for m in detail["messages"]] == [0, 1], detail


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
