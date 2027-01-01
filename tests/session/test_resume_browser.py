#!/usr/bin/env python3
"""Native chat saved-session browser journey using only the loopback proxy."""

from chat_driver import Chat
from chatgpt_driver import GPT
from test_resume_chat_start import show_detail


def chat_for(gpt, db, *args, **size):
    return Chat(args=("--session-db", str(db), *args), turns=[],
                env={"TERM_LLM_CONFIG": str(gpt.config)}, **size)


def assert_dialogue(request, expected):
    assert request["model"] == "gpt-6.2-sol", request
    assert request["reasoning"]["effort"] == "medium", request
    assert request["stream"] is True, request
    actual = [(m.get("type"), m.get("role"), m.get("content")) for m in request["input"]]
    assert actual == [("message", role, text) for role, text in expected], actual


def ask(gpt, db, question, answer, *options):
    result = gpt.run("ask", "--session-db", db, *options, question)
    assert result.returncode == 0 and result.stderr == b"", result.stderr
    assert result.stdout == (answer + "\n\n").encode(), result.stdout


def main():
    older_q, older_a = "Older orchard question", "Older answer with literal-%_needle"
    newer_q, newer_a = "Newer harbor question", "Newer harbor answer"
    launch, prompt, reply = "Launch system marker", "Selected continuation", "Selected reply"
    with GPT() as gpt:
        db = gpt.root / "browser.db"
        missing = gpt.run("ask", "--session-db", db, "--resume", "Not sent")
        assert missing.returncode != 0 and b"no session to resume" in missing.stderr, missing.stderr
        assert not db.exists() and not gpt.requests and gpt.gets == 0
        with chat_for(gpt, db) as chat:
            chat.send("/resume\r")
            chat.expect("No saved sessions")
            chat.send(b"\r\x03")
            chat.expect_idle()
            assert not db.exists() and not gpt.requests
            assert chat.quit() == 0
            assert b"\x1b[?1049l" in chat.raw and b"\x1b[?2004l" in chat.raw

        gpt.turns = [older_a, newer_a, reply]
        ask(gpt, db, older_q, older_a, "-m", "Seed system must not return")
        ask(gpt, db, newer_q, newer_a)
        older = show_detail(gpt, db, "#1")
        newer = show_detail(gpt, db, "#2")
        wire_before = db.read_bytes()
        with chat_for(gpt, db, "--resume=#2", "-m", launch) as chat:
            chat.expect(newer_a)
            gets_before = gpt.gets
            # Pinned Go composer/commands.go ranks name prefixes before the
            # single-letter alias. A trailing blank leaves the popup and lets
            # ExecuteCommand resolve the exact /r alias.
            chat.send("/r \r")
            chat.expect("> #2")
            chat.send("j")
            chat.expect("> #1")
            chat.send("i")
            chat.expect("Session preview #1")
            chat.expect(older_a)
            chat.send(b"\x1b")
            chat.expect("Saved sessions")
            chat.expect("> #1")
            chat.send(b"\x03")
            chat.expect(newer_a)
            assert db.read_bytes() == wire_before

            (chat.root / "pending.txt").write_text("Old attachment must not return", encoding="utf-8")
            chat.send("/file pending.txt\r")
            chat.expect("Directory Access")  # Pinned Go files.go::attachFile requests access.
            chat.send("\r")
            chat.expect("Attached pending.txt")
            chat.send("/system Transient system must not return\r")
            chat.expect("System prompt set for this session:")  # Go commands_session.go::cmdSystem.
            chat.send("/resume #1\r")
            chat.expect("Draft and attachments kept")
            assert len(gpt.requests) == 2 and db.read_bytes() == wire_before
            chat.send("/file clear\r")
            chat.expect("Cleared 1 attached file(s)")
            chat.send("/resume\r")
            chat.expect("> #2")
            chat.send("/not present\r")
            chat.expect("No matches")
            chat.send(b"\t\x15literal-%_needle\r")
            chat.expect("Saved sessions · /literal-%_needle")
            chat.expect("> #1")
            chat.send("i")
            chat.expect("Session preview #1")
            chat.expect(older_a)
            chat.send("\r")
            chat.expect("Resumed session #1")
            assert len(gpt.requests) == 2 and gpt.gets == gets_before
            assert db.read_bytes() == wire_before

            chat.send(prompt + "\r")
            chat.expect(reply)
            chat.expect_idle()
            assert len(gpt.requests) == 3
            assert_dialogue(gpt.requests[-1], [("developer", launch), ("user", older_q),
                            ("assistant", older_a), ("user", prompt)])
            assert chat.quit() == 0

        after = show_detail(gpt, db, "#1")
        assert after["session"]["id"] == older["session"]["id"]
        assert after["messages"][:-2] == older["messages"]
        assert after["messages"][-1]["text_content"] == reply
        assert show_detail(gpt, db, "#2") == newer
        assert len(gpt.requests) == 3
    print("OK: empty/abort, literal search and preview, chosen resume on the wire and same-ID save")


if __name__ == "__main__":
    main()
