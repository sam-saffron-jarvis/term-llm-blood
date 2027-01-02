#!/usr/bin/env python3
"""Go edit.FindMatch levels, line boundaries and failure receipts."""

import json
import stat

from ask_driver import Ask, tool


FUZZY = " (fuzzy match — old_text did not exactly match file content)"
CASES = [
    ("exact", "prefix target\r\nsuffix\r\n", "target", "NEW", "prefix NEW\r\nsuffix\r\n", "1 lines with 1 lines", ""),
    ("stripped", "line A\n\tline B\nline C\n", "line A\nline B", "new A\nnew B", "new A\nnew B\nline C\n", "2 lines with 2 lines", FUZZY),
    ("blank", "  one\n\ntwo\ntail\n", "one\ntwo\n", "NEW\n", "NEW\ntail\n", "3 lines with 1 lines", FUZZY),
    ("elided", "top\nfirst\nmiddle\nlast\ntail\n", "first\n<<<elided>>>\nlast", "NEW", "top\nNEW\ntail\n", "3 lines with 1 lines", FUZZY),
    # Go TestApplyMatch_NonContiguousWhitespaceSpan: replace the span in the file,
    # whose indentation can be shorter or longer than the anchor's.
    ("elided-tab", "\topen(1,\n\t\t2)\n\tclose()\nkeep()\n", "\topen(...    close()", "\tcall(3)", "\tcall(3)\nkeep()\n", "3 lines with 1 lines", FUZZY),
    ("elided-spaces", "    open(1,\n        2)\n    close()\nkeep()\n", "    open(...\tclose()", "\tcall(3)", "\tcall(3)\nkeep()\n", "3 lines with 1 lines", FUZZY),
    ("elided-eof", "\topen(1,\n\t\t2)\n\tclose()", "\topen(...    close()", "\tcall(3)", "\tcall(3)", "3 lines with 1 lines", FUZZY),
    ("elided-first", "\topen(1,\n\t\t2)\n\tclose()\nkeep()\n", "    open(...    close()", "\tcall(3)", "\tcall(3)\nkeep()\n", "3 lines with 1 lines", FUZZY),
    ("elided-inline", "pre(); open(1,\n\t2)\n\tclose() // note\nkeep()\n", "  open(...    close()", "\tcall(3)", "pre(); \tcall(3) // note\nkeep()\n", "3 lines with 1 lines", FUZZY),
    ("elided-crlf", "\topen(1,\r\n\t\t2)\r\n\tmid()\r\n\tclose(\r\n\t\t3)\r\nkeep()\r\n", "    open(1,\n        2)...    close(\n        3)", "\tcall(3)", "\tcall(3)\r\nkeep()\r\n", "5 lines with 1 lines", FUZZY),
    ("fuzzy", 'line A\n\tfmt.Println("hello world")\nline C\n', 'line A\n\tfmt.Prinltn("hello world")', "new A\nnew B", "new A\nnew B\nline C\n", "2 lines with 2 lines", FUZZY),
    ("crlf", "line A\r\n\tline B\r\nline C\r\n", "line A\nline B", "new A\nnew B", "new A\nnew B\nline C\r\n", "2 lines with 2 lines", FUZZY),
    ("delete", "leave!\r\nDELETE\r\ntail\r\n", "DELETE\r\n", "", "leave!\r\ntail\r\n", "1 lines with 0 lines", ""),
]


def check():
    files = {name: before for name, before, *_ in CASES}
    files["unmatched"] = "keep this file intact\n"
    files["mode"] = "old\n"
    calls = [dict(path=name, old_text=old, new_text=new) for name, _, old, new, *_ in CASES]
    calls += [dict(path="unmatched", old_text="not at all similar", new_text="NEW"),
              dict(path="mode", old_text="old", new_text="new"),
              dict(path="missing", old_text="old", new_text="new")]
    turns = [[tool(id=f"edit-{i}", name="edit_file", arguments=json.dumps(args))]
             for i, args in enumerate(calls)] + [["Finished."]]
    with Ask(args=("--tools", "edit_file", "--yolo"), files=files, turns=turns, start=.01, gap=.01) as s:
        mode_file = s.root / "mode"
        mode_file.chmod(0o751)
        assert s.finish(timeout=12) == 0, (s.stdout, s.stderr)
        replies = [m["content"] for m in s.requests[-1]["messages"] if m["role"] == "tool"]
        assert len(replies) == len(calls), replies
        for i, (name, _, _, _, after, counts, suffix) in enumerate(CASES):
            target = (s.root / name).resolve()
            assert target.read_bytes() == after.encode(), (name, target.read_bytes())
            assert replies[i] == f"Edited {target}: replaced {counts}{suffix}.", (name, replies[i])
        assert replies[-3] == "Error [EXECUTION_FAILED]: could not find old_text: search not found: not at all similar", replies
        assert replies[-1] == f"Error [FILE_NOT_FOUND]: {s.root.resolve() / 'missing'}", replies
        assert not (s.root / "missing").exists()
        assert (s.root / "unmatched").read_bytes() == files["unmatched"].encode()
        assert stat.S_IMODE(mode_file.stat().st_mode) == 0o751


if __name__ == "__main__":
    check()
    print("OK: direct edit honors Go matching levels, replacement bytes, and permission bits")
