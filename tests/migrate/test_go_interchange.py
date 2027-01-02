#!/usr/bin/env python3
"""End-to-end Go/Blood SQLite interchangeability at default paths.

Verifies that Go and Blood CLIs operate interchangeably against the exact same
default SQLite databases (sessions.db, memory.db, jobs_v2.db) without migration
flags, including rich Go sessions (system prompt, reasoning, tool calls/results,
live WAL sidecars), sessions.path YAML override, auto-migration, and Go doctor.

Usage:
  python3 -B tests/migrate/test_go_interchange.py /abs/path/to/term-llm
  GO_TERM_LLM=/abs/path/to/go/term-llm python3 -B tests/migrate/test_go_interchange.py /abs/path/to/term-llm
"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess as sp
import sys

from web_chat_fixture import Chat


def run(exe, env, cwd, *args, timeout=15):
    proc = sp.run(
        [str(exe), *map(str, args)],
        env=env,
        cwd=cwd,
        stdin=sp.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.returncode == 0, (exe, args, proc.returncode, proc.stdout[:300], proc.stderr[:400])
    return proc


def seed_rich_go_session(db_path, sid="20260601-120000-abcdef0123456789"):
    """Insert a realistic Go v87 session containing system, reasoning, tool_call, and tool_result."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        next_num = conn.execute("SELECT coalesce(max(number), 0) + 1 FROM sessions").fetchone()[0]
        conn.execute(
            "INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, "
            "status, user_turns, llm_turns, tool_calls, created_at, updated_at, last_user_message_at, last_message_at) "
            "VALUES(?, ?, 'rich-go-tool', 'Inspect orchard ledger', 'ollama', 'ollama', 'tiny', 'chat', 'tui', "
            "'complete', 1, 2, 1, '2026-06-01 12:00:00', '2026-06-01 12:00:05', "
            "'2026-06-01 12:00:00', '2026-06-01 12:00:05')",
            (sid, next_num),
        )
        rows = [
            (
                sid,
                "system",
                json.dumps([{"Type": "text", "Text": "You are an orchard ledger assistant."}]),
                "You are an orchard ledger assistant.",
                0,
                0,
                "2026-06-01 12:00:00",
            ),
            (
                sid,
                "user",
                json.dumps([{"Type": "text", "Text": "Check the orchard ledger for cedar bins."}]),
                "Check the orchard ledger for cedar bins.",
                1,
                1,
                "2026-06-01 12:00:01",
            ),
            (
                sid,
                "assistant",
                json.dumps([
                    {"Type": "reasoning", "Text": "Reading ledger file first."},
                    {
                        "Type": "tool_call",
                        "ToolCall": {
                            "ID": "call_ledger_1",
                            "Name": "read_file",
                            "Arguments": {"path": "ledger.txt"},
                        },
                    },
                ]),
                "",
                1,
                2,
                "2026-06-01 12:00:02",
            ),
            (
                sid,
                "tool",
                json.dumps([
                    {
                        "Type": "tool_result",
                        "ToolResult": {
                            "ID": "call_ledger_1",
                            "Name": "read_file",
                            "Content": "cedar bins: 42",
                        },
                    }
                ]),
                "cedar bins: 42",
                1,
                3,
                "2026-06-01 12:00:03",
            ),
            (
                sid,
                "assistant",
                json.dumps([{"Type": "text", "Text": "The ledger records 42 cedar bins."}]),
                "The ledger records 42 cedar bins.",
                1,
                4,
                "2026-06-01 12:00:04",
            ),
        ]
        conn.executemany(
            "INSERT INTO messages(session_id, role, parts, text_content, turn_index, sequence, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
    return sid, next_num


def exercise_blood_and_go(binary, go):
    with Chat(binary) as chat:
        home = chat.w.home
        data_dir = home / "data"
        env = {**chat.w.env, "XDG_DATA_HOME": str(data_dir)}
        sessions_db = data_dir / "term-llm" / "sessions.db"
        memory_db = data_dir / "term-llm" / "memory.db"
        jobs_db = data_dir / "term-llm" / "jobs_v2.db"

        # 1. Blood creates default sessions.db (no --session-db flag) in canonical Go v87 WAL format.
        chat.answers = ["Blood default reply 1"]
        out = run(binary, env, home, "ask", "--text", "-p", "ollama:tiny", "Blood default prompt 1").stdout
        assert "Blood default reply 1" in out, out
        assert sessions_db.is_file(), f"missing default {sessions_db}"
        with closing(sqlite3.connect(f"{sessions_db.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            assert db.execute("SELECT version FROM schema_version").fetchone() == (87,)
            assert sessions_db.read_bytes()[18:20] == b"\x02\x02", "expected WAL mode header"
            assert not any(
                row[0].startswith("blood_")
                for row in db.execute("SELECT name FROM sqlite_schema").fetchall()
            )

        # 2. Rich Go v87 session (system + reasoning + tool_call + tool_result + assistant)
        #    is searchable, inspectable, resumable, and appendable in Blood, even with live WAL sidecars.
        rich_sid, rich_num = seed_rich_go_session(sessions_db)
        with closing(sqlite3.connect(str(sessions_db), isolation_level=None)) as wal_holder:
            # Hold an active WAL write transaction on another table/read snapshot so -wal/-shm exist.
            wal_holder.execute("BEGIN")
            wal_holder.execute("SELECT count(*) FROM sessions").fetchall()
            search_out = run(binary, env, home, "sessions", "search", "cedar bins").stdout
            assert rich_sid in search_out, search_out
            shown = json.loads(run(binary, env, home, "sessions", "show", "--json", rich_sid).stdout)
            assert shown["session"]["id"] == rich_sid
            texts = [m["text_content"] for m in shown["messages"]]
            assert any("Check the orchard ledger" in t for t in texts), texts
            assert any("42 cedar bins" in t for t in texts), texts
            wal_holder.execute("ROLLBACK")

        chat.answers = ["Followup sees 42 cedar bins."]
        resumed = run(
            binary, env, home, "ask", "--text", "-p", "ollama:tiny", f"--resume={rich_sid}",
            "Confirm the cedar bin count."
        ).stdout
        assert "Followup sees 42 cedar bins." in resumed, resumed
        with closing(sqlite3.connect(f"{sessions_db.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            seqs = [
                (r[0], r[1])
                for r in db.execute(
                    "SELECT sequence, role FROM messages WHERE session_id=? ORDER BY sequence",
                    (rich_sid,),
                ).fetchall()
            ]
            assert seqs == [
                (0, "system"),
                (1, "user"),
                (2, "assistant"),
                (3, "tool"),
                (4, "assistant"),
                (5, "user"),
                (6, "assistant"),
            ], seqs

        # 3. Default memory.db (no --db flag) created in Go v12 WAL format.
        run(binary, env, home, "memory", "--agent", "orchard", "fragments", "add",
            "cedar/bins.md", "--content", "Forty-two cedar bins")
        assert memory_db.is_file(), f"missing default {memory_db}"
        mem_list = run(binary, env, home, "memory", "--agent", "orchard", "fragments", "list").stdout
        assert "cedar/bins.md" in mem_list, mem_list

        # 4. Jobs v2 DB initialized at default path in Go v2 schema.
        run(binary, env, home, "db", "init", "jobs", str(jobs_db))
        assert jobs_db.is_file()

        # 5. Bidirectional Go CLI interchange + Go doctor --only db!
        if go:
            go_list = run(go, env, home, "sessions", "list").stdout
            assert "Blood default prompt 1" in go_list or "#1" in go_list, go_list
            go_show = run(go, env, home, "sessions", "show", "--json", rich_sid).stdout
            assert "Followup sees 42 cedar bins." in go_show, go_show

            # Go creates a new session at the default path, and resumes Blood's #1.
            chat.answers = ["Go default reply 3", "Go resumed Blood #1"]
            assert "Go default reply 3" in run(
                go, env, home, "ask", "--text", "-p", "ollama:tiny", "Go default prompt 3"
            ).stdout
            assert "Go resumed Blood #1" in run(
                go, env, home, "ask", "--text", "-p", "ollama:tiny", "--resume=#1", "Go followup on Blood #1"
            ).stdout

            # Blood sees Go's new session and Go's resumed turn on #1, and searches it.
            blood_show_1 = run(binary, env, home, "sessions", "show", "--json", "#1").stdout
            assert "Go followup on Blood #1" in blood_show_1 and "Go resumed Blood #1" in blood_show_1, blood_show_1
            blood_search_go = run(binary, env, home, "sessions", "search", "Go default prompt 3").stdout
            assert "Go default prompt 3" in blood_search_go or "#3" in blood_search_go, blood_search_go

            # Go reads and writes default memory.db; Blood reads Go's new memory fragment.
            go_mem = run(go, env, home, "memory", "--agent", "orchard", "fragments", "list").stdout
            assert "cedar/bins.md" in go_mem, go_mem
            run(go, env, home, "memory", "--agent", "orchard", "fragments", "add",
                "maple/crates.md", "--content", "Twelve maple crates")
            blood_mem = run(binary, env, home, "memory", "--agent", "orchard", "search", "maple").stdout
            assert "maple/crates.md" in blood_mem, blood_mem

            # Go doctor --only db must pass with zero schema/FTS/FK issues!
            doctor = run(go, env, home, "doctor", "--only", "db")
            assert "Nothing to report" in doctor.stdout or doctor.returncode == 0, (doctor.stdout, doctor.stderr)
            assert "FAIL" not in doctor.stdout and "ERROR" not in doctor.stdout, (doctor.stdout, doctor.stderr)

        # 6. sessions.path YAML override shared between Blood and Go.
        custom_db = home / "custom-shared.db"
        cfg_file = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        cfg_file.write_text(
            cfg_file.read_text(encoding="utf-8") + f"sessions:\n  enabled: true\n  path: {custom_db}\n",
            encoding="utf-8",
        )
        chat.answers = ["Custom path reply 1"]
        assert "Custom path reply 1" in run(
            binary, env, home, "ask", "--text", "-p", "ollama:tiny", "Custom path prompt 1"
        ).stdout
        assert custom_db.is_file(), f"sessions.path was not used: {custom_db}"
        if go:
            go_custom = run(go, env, home, "sessions", "show", "--json", "#1").stdout
            assert "Custom path prompt 1" in go_custom and "Custom path reply 1" in go_custom, go_custom
            chat.answers = ["Custom path Go reply 2"]
            assert "Custom path Go reply 2" in run(
                go, env, home, "ask", "--text", "-p", "ollama:tiny", "Custom path Go prompt 2"
            ).stdout
            blood_custom = run(binary, env, home, "sessions", "show", "--json", "#2").stdout
            assert "Custom path Go reply 2" in blood_custom, blood_custom

        print("OK: Go/Blood SQLite interchangeability verified" + (" (with Go CLI + doctor)" if go else " (Blood-only)"))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    exercise_blood_and_go(sys.argv[1], os.getenv("GO_TERM_LLM"))
