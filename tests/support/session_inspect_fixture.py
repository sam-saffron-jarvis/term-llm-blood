"""Offline SQLite fixtures for the A42 session inspection tests."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3


# Public expectations keyed by the durable session number. All IDs share a
# prefix to also exercise exact-ID resolution versus ambiguous prefixes.
IDS = {
    1: "20260102-030405-a420000000000001",
    2: "20260102-030405-a420000000000002",
    3: "20260102-030405-a420000000000003",
}
NAMES = {1: "Plain Aster", 2: "Tool Birch", 3: "Pending Cedar"}
# Go's TUI keeps the expanded paste in both Part.Text and the display cache;
# UserPromptPart retains the unexpanded composer text as PromptExcerpt.
BIRCH_COMPOSER = "Birch question marker: [Pasted text #1 +2 lines] (end of Birch question)"
BIRCH_PASTE = (
    "First pasted note: an ordinary synthetic paragraph about looking up birch trees.\n"
    "Second pasted note: compare the leaves and bark before deciding."
)
DIALOGUE = {
    1: ("Plain question marker", "Plain reply marker"),
    2: (BIRCH_COMPOSER.replace("[Pasted text #1 +2 lines]", BIRCH_PASTE),
        "Birch before lookup marker", "Birch final reply marker"),
    3: ("Cedar question marker", "Cedar before pending call marker"),
}

# Tool names may be summarized. These payload and call-ID markers must never
# appear in Blood inspection or export; they are synthetic, not credentials.
TOOL_NAMES = {2: "fixture_lookup", 3: "fixture_pending"}
HIDDEN_MARKERS = (
    "birch-private-call-id",
    "birch-private-argument",
    "birch-private-result",
    "birch-private-tool-text",
    "cedar-private-call-id",
    "cedar-private-argument",
)

_SCHEMA = Path(__file__).resolve().parents[2] / "src/internal/sqliteutil/schema.inc"
_STAMP = "2026-01-02T03:04:05Z"


def _session_ddl():
    # This generated array uses C string literals with JSON-compatible escapes.
    # Do not parse the unrelated schema arrays or split at SQL semicolons.
    _, declaration, following = _SCHEMA.read_text(encoding="utf-8").partition(
        "static const char ddl_sessions[]=\n"
    )
    if not declaration:
        raise ValueError("missing ddl_sessions declaration")
    fragments = []
    for line in following.splitlines():
        last = line.endswith(";")
        fragment = json.loads(line[:-1] if last else line)
        if not isinstance(fragment, str):
            raise ValueError("expected a ddl_sessions string literal")
        fragments.append(fragment)
        if last:
            return "".join(fragments)
    raise ValueError("unterminated ddl_sessions declaration")


def create_v87(path: Path) -> None:
    """Exclusively create an empty 0600 v87 DB in a private test directory.

    The caller owns the directory. The connection is closed on return; the
    rollback journal mode gives a standalone snapshot with no WAL to replay.
    """
    ddl = _session_ddl()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("BEGIN;\n" + ddl + "\nCOMMIT;")


def _message(number, sequence, turn_index, role, text, parts=None):
    if parts is None:
        parts = [{"Type": "text", "Text": text}]
    return IDS[number], sequence, turn_index, role, text, json.dumps(parts), _STAMP


def _call(number, call_id, argument):
    return {
        "Type": "tool_call",
        "ToolCall": {"Name": TOOL_NAMES[number], "ID": call_id, "Arguments": {"query": argument}},
    }


def seed(root: Path) -> Path:
    """Create and close root/a42-sessions.db; return its absolute path."""
    path = Path(root).absolute() / "a42-sessions.db"
    create_v87(path)
    birch_id, birch_arg, birch_result, birch_text, cedar_id, cedar_arg = HIDDEN_MARKERS
    # Store in reverse sequence order so insertion IDs cannot be used as the
    # transcript order. The legacy control remains a dense pair; the tool and
    # interrupted sessions have intentional sequence gaps and stored indices.
    rows = (
        _message(1, 1, 1, "assistant", DIALOGUE[1][1]),
        _message(1, 0, 1, "user", DIALOGUE[1][0]),
        _message(2, 8, 4, "assistant", DIALOGUE[2][2]),
        _message(2, 5, 4, "tool", "", [
            {
                "Type": "tool_result",
                "ToolResult": {"Name": TOOL_NAMES[2], "ID": birch_id, "Content": birch_result},
            },
            {"Type": "text", "Text": birch_text},
        ]),
        _message(2, 4, 4, "assistant", "", [_call(2, birch_id, birch_arg)]),
        _message(2, 2, 4, "assistant", DIALOGUE[2][1]),
        _message(2, 0, 4, "user", DIALOGUE[2][0], [
            {"Type": "text", "Text": DIALOGUE[2][0], "PromptExcerpt": BIRCH_COMPOSER},
        ]),
        _message(3, 4, 7, "assistant", "", [_call(3, cedar_id, cedar_arg)]),
        _message(3, 2, 7, "assistant", DIALOGUE[3][1]),
        _message(3, 0, 7, "user", DIALOGUE[3][0]),
    )
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.executemany(
                """INSERT INTO sessions (
                       id,number,name,summary,provider,model,mode,status,created_at,updated_at,
                       last_user_message_at,last_message_at,user_turns,tool_calls
                   ) VALUES (?,?,?,'','fixture','fixture-model','chat',?,?,?,?,?,1,?)""",
                (
                    (IDS[n], n, NAMES[n], status, _STAMP, _STAMP, _STAMP, _STAMP, int(n > 1))
                    for n, status in ((1, "complete"), (2, "complete"), (3, "interrupted"))
                ),
            )
            db.executemany(
                """INSERT INTO messages (
                       session_id,sequence,turn_index,role,text_content,parts,created_at
                   ) VALUES (?,?,?,?,?,?,?)""",
                rows,
            )
    return path
