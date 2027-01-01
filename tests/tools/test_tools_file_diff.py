#!/usr/bin/env python3
"""Successful native file diffs are observable without changing tool receipts."""

import json

from ask_driver import Ask, tool
from chat_driver import Chat


def ask_diff():
    created = "lead\r\nold\n"
    steps = [
        ("write_file", dict(path="small.txt", content=created)),
        ("edit_file", dict(path="small.txt", old_text="old", new_text="new")),
        ("edit_file", dict(path="small.txt", old_text="this does not match", new_text="never")),
        ("write_file", dict(path="large.txt", content="x" * (20 * 1024))),
    ]
    turns = [[tool(id=f"c{i}", name=name, arguments=json.dumps(args))]
             for i, (name, args) in enumerate(steps)] + [["Done."]]
    with Ask(args=("--json", "--tools", "write_file,edit_file", "--yolo"),
             turns=turns, start=.02, gap=.01) as s:
        assert s.finish(timeout=12) == 0, (s.stdout, s.stderr)
        events = [json.loads(line) for line in s.stdout.splitlines()]
        diffs = [event for event in events if event["type"] == "diff"]
        assert len(diffs) == 2, [(e["type"], e.get("call_id")) for e in events]
        path = (s.root / "small.txt").resolve()
        assert path.read_bytes() == b"lead\r\nnew\n"
        expected = [dict(path=str(path), old="", new=created, line=1, operation="create"),
                    dict(path=str(path), old="old", new="new", line=2)]
        for i, (event, fields) in enumerate(zip(diffs, expected)):
            payload = {key: value for key, value in event.items() if key not in {"seq", "ts", "type"}}
            assert payload == fields, event
            prev = events[events.index(event) - 1]
            assert prev["type"] == "tool.completed" and prev["call_id"] == f"c{i}" and prev["success"]
        receipts = [m["content"] for m in s.requests[-1]["messages"] if m["role"] == "tool"]
        assert receipts[:2] == [f"Created new file: {path} (2 lines).",
                                f"Edited {path}: replaced 1 lines with 1 lines."], receipts
        assert len((s.root / "large.txt").read_bytes()) == 20 * 1024


def chat_diff():
    refused = dict(path="denied.txt", old_text="Rose Ash", new_text="Never shown as a diff")
    allowed = dict(path="edited.txt", old_text="Violet Lantern 63", new_text="Silver Meadow 74")
    turns = [{"calls": [("deny", "edit_file", refused)]}, {"calls": [("allow", "edit_file", allowed)]}, ["Done."]]
    with Chat(args=("--tools", "edit_file", "--approval", "prompt", "--no-search"), turns=turns,
              files={"denied.txt": "Rose Ash\n", "edited.txt": "head\nViolet Lantern 63\n"},
              cols=120, rows=32) as s:
        s.send("Review both proposed edits.\r")
        s.expect("y/n")
        s.send("n")
        s.expect("y/n")
        assert (s.root / "denied.txt").read_bytes() == b"Rose Ash\n"
        assert (s.root / "edited.txt").read_bytes() == b"head\nViolet Lantern 63\n"
        s.send("y")
        s.expect(f"Edit: {(s.root / 'edited.txt').resolve()}")
        s.expect("Done.")
        assert "2- Violet Lantern 63" in s.text and "2+ Silver Meadow 74" in s.text, s.text[-1600:]
        assert "Edit: " + str((s.root / "denied.txt").resolve()) not in s.text
        assert (s.root / "denied.txt").read_bytes() == b"Rose Ash\n"
        assert (s.root / "edited.txt").read_bytes() == b"head\nSilver Meadow 74\n"
        s.expect_idle()
        assert s.quit() == 0


if __name__ == "__main__":
    ask_diff()
    chat_diff()
    print("OK: approved write/edit diffs reach JSONL and chat, not provider receipts")
