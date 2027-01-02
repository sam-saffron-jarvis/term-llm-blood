#!/usr/bin/env python3
"""Resume flag boundaries and text-only replay through the native executable."""

import json

from chatgpt_driver import GPT
from test_resume_browser import ask, assert_dialogue
from test_resume_chat_start import show_detail


def main():
    old_system = "Historical system canary"
    pipe = b"Historical pipe canary\n"
    file_content = "Historical attachment canary"
    with GPT() as gpt:
        db = gpt.root / "flags.db"
        file = gpt.root / "fixture.txt"
        file.write_text(file_content, encoding="utf-8")
        gpt.turns = ["Piped answer", "Fresh answer", "Latest answer", "Resumed answer",
                     "Literal answer"]
        result = gpt.run("ask", "--session-db", db, "-m", old_system, "-f", file, stdin=pipe)
        assert result.returncode == 0 and result.stdout == b"Piped answer\n\n", result.stderr
        assert show_detail(gpt, db, "#1")["messages"][0]["text_content"] == ""

        # A resume-looking token used as a split flag value is not a resume.
        ask(gpt, db, "Fresh question", "Fresh answer", "-m", "--resume=#1")
        assert_dialogue(gpt.requests[-1], [("developer", "--resume=#1"), ("user", "Fresh question")])
        # Trimmed empty selects latest and leaves the next token as the prompt.
        ask(gpt, db, "12345", "Latest answer", "--resume=#1", "-r= \t ", "-m", "")
        assert_dialogue(gpt.requests[-1], [("user", "Fresh question"),
                        ("assistant", "Fresh answer"), ("user", "12345")])

        ask(gpt, db, "Next question", "Resumed answer", "-r=#2", "--resume= #1 ", "-m", "Current system")
        request = gpt.requests[-1]
        assert_dialogue(request, [("developer", "Current system"), ("user", "[input not saved]"),
                        ("assistant", "Piped answer"), ("user", "Next question")])
        wire = json.dumps(request)
        for marker in (old_system, pipe.decode().strip(), file_content, file.name):
            assert marker in json.dumps(gpt.requests[0]) and marker not in wire, marker

        ask(gpt, db, "--resume=#1", "Literal answer", "-m", "", "--")
        assert_dialogue(gpt.requests[-1], [("user", "--resume=#1")])
        assert show_detail(gpt, db, "#1")["session"]["user_turns"] == 2
        assert show_detail(gpt, db, "#2")["session"]["user_turns"] == 2
        assert show_detail(gpt, db, "#3")["session"]["user_turns"] == 1

        # With an explicit inline override, the provider body cap still applies
        # to the encoded resumed conversation before any POST.
        snapshot = db.read_bytes()
        result = gpt.run("ask", "--session-db", db, "--resume=#1", "--inline-max-bytes=9MiB",
                         "Too large", stdin=b"x" * (8 * 1024 * 1024 + 1), timeout=20)
        assert result.returncode != 0 and b"request body too large" in result.stderr, result.stderr
        assert len(gpt.requests) == 5 and db.read_bytes() == snapshot
    print("OK: attached and bare resume values, literal arguments, blank input projection, body cap")


if __name__ == "__main__":
    main()
