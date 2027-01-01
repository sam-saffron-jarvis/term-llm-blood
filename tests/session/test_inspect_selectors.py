#!/usr/bin/env python3
"""Blood A42 inspection: filtering, ordering, and selectors use the same broad view.

Usage: python3 -B tests/session/test_inspect_selectors.py /absolute/path/to/term-llm
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from session_inspect_fixture import create_v87


IDS = {
    1: "20250101-120000-1111111111111111",
    2: "20250102-120000-abc1234522222222",
    3: "20250103-120000-def4567833333333",
    4: "20250102-120000-abc1234944444444",
    5: "20250103-120000-def4567955555555",
}
PREFIX_LENGTH = 24  # timestamp plus eight hex digits distinguishes all IDs
NAMES = {1: "PlainControl", 2: "CompletedTool", 3: "PendingTool",
         4: "CollisionControl", 5: "ArchivedControl"}


def fixture(root):
    db = root / "selectors.db"
    create_v87(db)
    # Put #3 before #2 in insertion order so the tie cannot rely on it.
    rows = [
        (1, "exec", "other", None, "2025-01-01T00:00:00Z", 0, "complete"),
        (3, "chat", "shared", "", "2025-01-03T00:00:00Z", 0, "interrupted"),
        (2, "ask", "raw", "shared", "2025-01-03T00:00:00Z", 0, "complete"),
        (4, "chat", "other", None, "2025-01-02T00:00:00Z", 0, "complete"),
        (5, "chat", "shared", None, "2025-01-04T00:00:00Z", 1, "complete"),
    ]

    def text(value):
        return {"Type": "text", "Text": value}

    with closing(sqlite3.connect(db)) as conn, conn:
        for number, mode, provider, key, updated, archived, status in rows:
            conn.execute(
                "INSERT INTO sessions (id, number, name, mode, provider, provider_key, "
                "model, created_at, updated_at, archived, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'test-model', '2025-01-01T00:00:00Z', ?, ?, ?)",
                (IDS[number], number, NAMES[number], mode, provider, key, updated,
                 archived, status),
            )
            messages = [("user", text(f"Prompt for {NAMES[number]}"))]
            if number in (2, 3):
                messages.append(("assistant", {
                    "Type": "tool_call", "ToolCall": {"ID": "call_1", "Name": "read_file"},
                }))
            if number == 2:
                messages.append(("tool", {
                    "Type": "tool_result", "ToolResult": {"ID": "call_1", "Name": "read_file"},
                }))
            if number != 3:
                messages.append(("assistant", text(f"Reply for {NAMES[number]}")))
            conn.executemany(
                "INSERT INTO messages (session_id, sequence, turn_index, role, parts, text_content) "
                "VALUES (?, ?, 1, ?, ?, ?)",
                [(IDS[number], sequence, role, json.dumps([part]), part.get("Text", ""))
                 for sequence, (role, part) in enumerate(messages)],
            )
    db.chmod(0o600)
    return db


def check(binary, root):
    db = fixture(root)
    env = {"TERM": "dumb", "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                 "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        directory = root / name.lower()
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir(mode=0o700)
    config.write_text("{}\n", encoding="utf-8")
    config.chmod(0o600)
    env["TERM_LLM_CONFIG"] = str(config)

    def run(*args):
        return subprocess.run([str(binary), "sessions", "--session-db", str(db), *args],
                              cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", timeout=10)

    def success(*args):
        proc = run(*args)
        assert proc.returncode == 0 and not proc.stderr, (args, proc.returncode, proc.stderr)
        return proc.stdout

    def listed(expected, *flags):
        out = success("list", *flags)
        if not expected:
            assert out.strip() == "No sessions found.", (flags, out)
            return
        lines = out.splitlines()
        assert len(lines) == len(expected), (flags, out)
        for line, number in zip(lines, expected):
            assert line.startswith(f"#{number} {IDS[number]} "), (flags, line)
            assert line.endswith(f" {NAMES[number]}"), (flags, line)

    listed([3, 2, 4, 1])
    listed([3, 2], "--limit", "2")
    listed([3, 2], "--provider=shared")  # provider key override and empty-key fallback
    listed([], "--provider", "raw")
    listed([3, 4], "--mode=chat")
    listed([1], "--mode", "exec")
    listed([2], "--provider", "shared", "--mode", "ask", "--limit=1")

    def shown(number, selector):
        detail = json.loads(success("show", "--json", selector))
        meta = detail["session"]
        assert (meta["number"], meta["id"]) == (number, IDS[number]), (selector, meta)
        assert any(message["role"] == "user" and
                   message["text_content"] == f"Prompt for {NAMES[number]}"
                   for message in detail["messages"]), (selector, detail)
        return detail

    for number in (2, 3):
        exact = shown(number, IDS[number])
        for selector in (str(number), f"#{number}", IDS[number][:PREFIX_LENGTH]):
            assert shown(number, selector) == exact, selector
    shown(4, IDS[4])  # The prefix collision includes a real, replayable plain record.
    shown(3, IDS[3][:PREFIX_LENGTH - 1])  # Archived #5 shares this prefix but does not count.

    def rejected(selector, diagnostic):
        proc = run("show", "--json", selector)
        assert proc.returncode != 0 and not proc.stdout, (selector, proc)
        assert diagnostic in proc.stderr, (selector, proc.stderr)

    rejected(IDS[2][:PREFIX_LENGTH - 1], "ambiguous session selector")  # #2 and #4
    for selector in ("20250109-", "#999", "20250102-120000-%", "#5", IDS[5],
                     IDS[5][:PREFIX_LENGTH]):
        rejected(selector, "session not found")


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a42-selectors-") as tmp:
        check(binary, Path(tmp).resolve())
    print("OK: broad session list, filtering, ordering and selectors")


if __name__ == "__main__":
    main()
