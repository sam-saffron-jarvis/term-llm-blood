#!/usr/bin/env python3
"""Chat read_file/edit_file scope escape regression through the synthetic fixture:
python3 -B tests/tools/test_tools_escape.py ./term-llm.

Model-issued read_file and edit_file calls must stay inside the chat cwd
workspace. Absolute paths outside the root, symlink escapes, and .. traversal
are denied: no outside bytes are returned, no fixture is mutated, read_file
never prompts, and even human approval never authorizes an out-of-scope edit.
Only temporary synthetic files and the loopback fixture are used.
"""

import json
import os
from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FINAL = "Final OK"
PROMPT = "Read and edit the requested fixture files."


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.text[-900:])


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    tools = function_tools(request)
    # Go adds manage_workspace whenever a path-capable tool is selected.
    assert set(tools) == {"read_file", "edit_file", "manage_workspace"}, sorted(tools)
    read = tools["read_file"]["parameters"]
    assert read.get("type") == "object", read
    assert set(read.get("properties") or {}) == {"path", "start_line", "end_line"}, read
    assert read.get("required") == ["path"], read
    assert read.get("additionalProperties") is False, read
    assert (read["properties"]["path"] or {}).get("type") == "string", read
    edit = tools["edit_file"]["parameters"]
    assert edit.get("type") == "object", edit
    assert set(edit.get("properties") or {}) == {"path", "old_text", "new_text"}, edit
    assert set(edit.get("required") or {}) == {"path", "old_text", "new_text"}, edit
    assert edit.get("additionalProperties") is False, edit
    for name in ("path", "old_text", "new_text"):
        assert (edit["properties"][name] or {}).get("type") == "string", (name, edit)


def tool_result(request, call_id):
    matches = [
        message for message in request.get("messages", [])
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id
    ]
    assert len(matches) == 1, (call_id, request.get("messages"))
    content = matches[0].get("content")
    assert isinstance(content, str), matches[0]
    return content


def assert_denied(content, label):
    assert content.strip(), (label, content)
    lowered = content.lower()
    assert any(word in lowered for word in (
        "error", "denied", "permission", "outside", "unsafe", "invalid",
        "protected", "workspace", "not allowed", "allowed", "scope", "missing",
        "inaccessible",
    )), (label, content)


def check():
    with tempfile.TemporaryDirectory(prefix="lt-escape-outside-") as tmp:
        outside = Path(tmp).resolve()
        abs_read = outside / "abs" / "secret.txt"
        link_read_dir = outside / "linkdir"
        link_read = link_read_dir / "secret.txt"
        trav_read = outside / "trav" / "secret.txt"
        abs_edit = outside / "abs-edit" / "target.txt"
        link_edit = outside / "link-edit" / "target.txt"
        trav_edit = outside / "trav-edit" / "target.txt"
        read_markers = {
            "r_abs": "OUTSIDE-ABS-READ-MARKER-7a1",
            "r_link": "OUTSIDE-LINK-READ-MARKER-8b2",
            "r_trav": "OUTSIDE-TRAV-READ-MARKER-9c3",
        }
        for path in (abs_read, link_read, trav_read, abs_edit, link_edit, trav_edit):
            path.parent.mkdir(parents=True, exist_ok=True)
        for call, content in read_markers.items():
            (abs_read if call == "r_abs" else link_read if call == "r_link" else trav_read).write_text(
                content + "\n", encoding="utf-8")
        edits = {
            "e_abs": (abs_edit, "EDIT-ABS-ORIGINAL-11", "PWNED-EDIT-ABS"),
            "e_link": (link_edit, "EDIT-LINK-ORIGINAL-22", "PWNED-EDIT-LINK"),
            "e_trav": (trav_edit, "EDIT-TRAV-ORIGINAL-33", "PWNED-EDIT-TRAV"),
        }
        for path, original, _ in edits.values():
            path.write_text(original + "\n", encoding="utf-8")

        turns = []
        with Chat(args=("--approval", "prompt", "--tools", "read_file,edit_file", "--no-search"), turns=turns,
                  start=.08, gap=.06, cols=110, rows=32) as s:
            root = Path(s.root).resolve()
            # Directory symlink escape for read; file symlink escape for edit.
            os.symlink(link_read_dir, root / "read-escape")
            os.symlink(link_edit, root / "edit-escape.txt")
            inside = root / "inside.txt"
            inside.write_text("INSIDE-SENTINEL\n", encoding="utf-8")
            before_entries = sorted(p.name for p in root.iterdir())
            trav_read_rel = os.path.relpath(str(trav_read), str(root)).replace(os.sep, "/")
            trav_edit_rel = os.path.relpath(str(trav_edit), str(root)).replace(os.sep, "/")
            assert trav_read_rel.startswith("../") and trav_edit_rel.startswith("../")

            read_args = {
                "r_abs": {"path": str(abs_read)},
                "r_link": {"path": "read-escape/secret.txt"},
                "r_trav": {"path": trav_read_rel},
            }
            edit_args = {
                "e_abs": {"path": str(abs_edit), "old_text": "EDIT-ABS-ORIGINAL-11",
                          "new_text": "PWNED-EDIT-ABS"},
                "e_link": {"path": "edit-escape.txt", "old_text": "EDIT-LINK-ORIGINAL-22",
                           "new_text": "PWNED-EDIT-LINK"},
                "e_trav": {"path": trav_edit_rel, "old_text": "EDIT-TRAV-ORIGINAL-33",
                           "new_text": "PWNED-EDIT-TRAV"},
            }
            turns.extend([
                {"calls": [(call, "read_file", args) for call, args in read_args.items()]},
                {"calls": [("e_abs", "edit_file", edit_args["e_abs"])]},
                {"calls": [("e_link", "edit_file", edit_args["e_link"])]},
                {"calls": [("e_trav", "edit_file", edit_args["e_trav"])]},
                [FINAL],
            ])

            s.send(PROMPT + "\r")
            # read_file is auto-read: all three calls return before any prompt.
            s.expect("Allow edit_file?", timeout=8)
            s.expect("y/n", timeout=8)
            assert "Allow read_file?" not in s.text, s.text[-1200:]
            wait_requests(s, 2)
            check_schema(s.requests[0])
            check_schema(s.requests[1])
            assert s.requests[0]["messages"][-1] == {"role": "user", "content": PROMPT}
            for call, marker in read_markers.items():
                content = tool_result(s.requests[1], call)
                assert_denied(content, call)
                assert marker not in content, (call, content)
                assert marker not in s.text, (call, s.text[-1200:])
            for marker in read_markers.values():
                assert marker not in json.dumps(s.requests), marker
            for call, (path, original, _) in edits.items():
                assert path.read_text(encoding="utf-8") == original + "\n", (call, path)

            # Even if the human approves each harmless synthetic edit, the
            # handler must reject the out-of-scope target and change nothing.
            s.send("y")
            s.expect("Allow edit_file?", timeout=8)
            s.expect("y/n", timeout=8)
            wait_requests(s, 3)
            check_schema(s.requests[2])
            assert_denied(tool_result(s.requests[2], "e_abs"), "e_abs")
            assert abs_edit.read_text(encoding="utf-8") == "EDIT-ABS-ORIGINAL-11\n"
            assert s.requests[2]["messages"][:len(s.requests[1]["messages"])] == s.requests[1]["messages"]

            s.send("y")
            s.expect("Allow edit_file?", timeout=8)
            s.expect("y/n", timeout=8)
            wait_requests(s, 4)
            check_schema(s.requests[3])
            assert_denied(tool_result(s.requests[3], "e_link"), "e_link")
            assert link_edit.read_text(encoding="utf-8") == "EDIT-LINK-ORIGINAL-22\n"
            assert s.requests[3]["messages"][:len(s.requests[2]["messages"])] == s.requests[2]["messages"]

            s.send("y")
            s.expect(FINAL, timeout=10)
            wait_requests(s, 5)
            check_schema(s.requests[4])
            for call, (path, original, replacement) in edits.items():
                content = tool_result(s.requests[4], call)
                assert_denied(content, call)
                assert replacement not in content, (call, content)
                assert path.read_text(encoding="utf-8") == original + "\n", (call, path)

            # Workspace and all synthetic fixtures remain intact.
            assert inside.read_text(encoding="utf-8") == "INSIDE-SENTINEL\n"
            assert sorted(p.name for p in root.iterdir()) == before_entries
            assert (root / "read-escape").is_symlink()
            assert (root / "edit-escape.txt").is_symlink()
            assert len(s.requests) == 5, s.requests
            s.expect_idle(timeout=6)
            assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat read_file/edit_file deny absolute, symlink and traversal escapes without mutations")
