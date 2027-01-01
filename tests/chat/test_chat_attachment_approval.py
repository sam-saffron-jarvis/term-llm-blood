#!/usr/bin/env python3
"""Go chat file/directory grant semantics, including denial, in a real PTY."""

import json

from chat_driver import Chat


with Chat(cwd="work", cols=110, rows=28, gap=.01, turns=[["DENIED-LANE"], ["ALLOWED-LANE"]], files={
    "work/a note.txt": "AUTHORIZED-ALPHA\n",
    "work/b note.txt": "AUTHORIZED-BETA\n",
    "work-other/private.txt": "NEVER-SEND-THIS\n",
}) as s:
    store = s.root / ".local/share/term-llm/approved_dirs.json"
    work = s.root / "work"
    (work / "root-alias").symlink_to("/")
    (work / "outside.txt").symlink_to(s.root / "work-other/private.txt")

    s.send("/dirs add root-alias\r")
    s.expect("cannot approve root directory")
    assert not store.exists(), s.text

    # Enter must not accept a grant if the terminal can't display its scope.
    s.resize(23, 4)
    s.read(.2)
    s.send("/f a note.txt\r")
    s.expect("Enlarge terminal to")
    s.send("\r")
    s.read(.15)
    assert not store.exists() and not s.requests, s.text
    s.send("\x1b")
    s.resize(110, 28)
    s.read(.2)

    # A bracketed paste plus Enter is not explicit approval, even for /dirs add.
    s.send("\x1b[200~/dirs add .\x1b[201~\r")
    s.expect("pasted or queued text cannot grant consent")
    assert not store.exists(), s.text

    s.send("/dirs add .\r")
    s.expect("Approved directory: .")
    assert json.loads(store.read_text())["directories"] == [str(work)], store.read_text()
    s.send("/dirs\r")
    s.expect("Approved Directories")

    # A symlink under the grant resolves outside it, even when the directories
    # share a prefix. Deny the proposed grant and make sure nothing was staged.
    # A Tab already waiting when the dialog opens is not a confirmation.
    s.send("/file outside.txt\r\t")
    s.expect("Directory Access")
    s.expect("work-other/private.txt")
    assert json.loads(store.read_text())["directories"] == [str(work)], store.read_text()
    s.send("\x1b[B" * 8 + "\r")
    s.expect("File access denied.")
    assert json.loads(store.read_text())["directories"] == [str(work)], store.read_text()
    assert not s.requests
    s.send("no attachment please\r")
    s.expect("DENIED-LANE")
    s.expect_idle()
    assert s.requests[0]["messages"][-1]["content"] == "no attachment please", s.requests

    s.send("/f * note.txt\r")
    s.expect("Attached 2 files")
    s.send("/file\r")
    s.expect("Attached Files")
    s.expect("a note.txt")
    s.expect("b note.txt")
    s.send("/file clear\r")
    s.expect("Cleared 2 attached file(s).")
    s.send("/file\r")
    s.expect("No files attached.")
    s.send("/file a note.txt\r")
    s.expect("Attached a note.txt")
    s.send("/file a note.txt\r")
    s.expect("Files already attached.")
    s.send("describe first note\r")
    s.expect("ALLOWED-LANE")
    s.expect_idle()
    content = s.requests[1]["messages"][-1]["content"]
    assert content.startswith("describe first note\n\nThe following user-provided file attachments"), content
    assert content.count("AUTHORIZED-ALPHA") == 1 and "AUTHORIZED-BETA" not in content, content
    assert "NEVER-SEND-THIS" not in repr(s.requests), s.requests
    assert str(work) not in repr(s.requests), s.requests

    s.send("/dirs rm .\r")
    s.expect("Removed approved directory: .")
    assert json.loads(store.read_text())["directories"] == [], store.read_text()
    s.send("/file a note.txt\r")
    s.expect("Directory Access")
    s.send("\x1b")
    s.expect("File access denied.")
    assert not json.loads(store.read_text())["directories"], store.read_text()
    assert len(s.requests) == 2
    assert s.quit() == 0, s.text

print("OK: /file consent gates actual paths, /dirs grants and revocations persist, denied data does not reach the provider")
