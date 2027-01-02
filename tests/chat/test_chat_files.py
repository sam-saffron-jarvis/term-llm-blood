#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_files.py ./term-llm."""

import time

from chat_driver import Chat


ANSWER = "FILE-REPLY-91"
QUESTION = "Summarize the attached note."
FILE_BODY = "alpha-file-line\nbeta-file-line 42\n"


def pump_until(s, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while True:
        s.read(0.03)
        try:
            value = predicate()
        except OSError:
            value = None
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(("timed out", s.text[-800:]))


def last_user_text(request):
    for message in reversed(request["messages"]):
        if message.get("role") == "user":
            content = message.get("content", "")
            if isinstance(content, list):
                content = "".join(
                    part.get("text", "") for part in content
                    if isinstance(part, dict)
                )
            assert isinstance(content, str), content
            return content
    raise AssertionError(("no user message", request))


with Chat(turns=[[ANSWER]], start=.08, gap=.06, cols=80, rows=24) as s:
    note = s.root / "local-note.txt"
    note.write_text(FILE_BODY, encoding="utf-8")

    # /file attaches local text to the next message without calling the model.
    s.send(f"/file {note}\r")
    # Pinned Go files.go: attachFile prompts when no approved directory
    # contains the file, even for a file inside the working directory.
    s.expect("Directory Access")
    s.send("\t")
    s.expect("Attached local-note.txt")
    assert s.requests == [], s.requests
    assert note.is_file(), note

    s.send(QUESTION + "\r")
    s.expect(ANSWER, timeout=5)
    # Let the completed response leave the busy state before exporting.
    s.read(0.35)
    assert len(s.requests) == 1, s.requests
    prompt = last_user_text(s.requests[0])
    assert "alpha-file-line" in prompt, prompt
    assert "beta-file-line 42" in prompt, prompt
    assert QUESTION in prompt, prompt
    assert "/file" not in prompt, prompt

    export_path = s.root / "transcript.md"
    assert not export_path.exists(), export_path
    s.send(f"/export {export_path}\r")

    def exported():
        if not export_path.is_file():
            return ""
        data = export_path.read_text(encoding="utf-8")
        if ANSWER not in data or QUESTION not in data:
            return ""
        return data

    markdown = pump_until(s, exported)
    assert "# " in markdown, markdown
    assert len(s.requests) == 1, s.requests
    original = export_path.read_bytes()

    # Re-exporting to the same existing path must fail without clobbering it.
    s.send(f"/export {export_path}\r")
    s.read(0.4)
    assert export_path.read_bytes() == original, export_path.read_text(encoding="utf-8")
    assert len(s.requests) == 1, s.requests

    # Any other pre-existing markdown file is preserved too.
    existing = s.root / "existing.md"
    existing.write_text("KEEP-EXISTING\n", encoding="utf-8")
    s.send(f"/export {existing}\r")
    s.read(0.4)
    assert existing.read_text(encoding="utf-8") == "KEEP-EXISTING\n"
    assert len(s.requests) == 1, s.requests

    assert s.quit() == 0, s.text
    assert len(s.requests) == 1, s.requests
    assert export_path.read_bytes() == original

# The fence names the file's language, as Go's embeddedFileFenceLanguage does.
with Chat(turns=[[ANSWER]], start=.08, gap=.06, cols=80, rows=24) as s:
    source = s.root / "sample.blood"
    source.write_text("pub fn main() -> u8 { 0 }\n", encoding="utf-8")
    s.send(f"/file {source}\r")
    s.expect("Directory Access")
    s.send("\t")
    s.expect("Attached sample.blood")
    s.send(QUESTION + "\r")
    s.expect(ANSWER, timeout=5)
    prompt = last_user_text(s.requests[0])
    assert "```blood\npub fn main() -> u8 { 0 }\n" in prompt, prompt
    s.read(0.35)
    assert s.quit() == 0, s.text

print("OK: /file attaches local text; /export writes markdown once and never clobbers")
