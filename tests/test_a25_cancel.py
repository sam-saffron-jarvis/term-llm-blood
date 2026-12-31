"""Esc before the first SSE byte replaces progress with a clearable notice."""

import re

from footer25_fixture import Footer


def main():
    identity = "developer · qwen3.5:9b"
    draft = "new draft"
    with Footer(args=("@developer",)) as f:
        idle = f.wait(lambda v: v.status.startswith(identity))
        assert re.fullmatch(
            re.escape(identity) + r"(?: · tools:[0-9]+)?", idle.status
        ), idle.lines

        f.send("Please tell me about pears.\r")
        thinking = f.wait(lambda v: len(f.requests) >= 1 and "Thinking" in v.status)
        assert thinking.status.startswith(idle.status), thinking.lines
        assert "Responding" not in thinking.status, thinking.lines

        # Keep the first mock SSE byte gated throughout cancellation and editing.
        f.send("\x1b")
        cancelled = f.wait(lambda v: v.status.strip() == "Cancelled")
        assert cancelled.lines[-3] == "❯ Type a message...", cancelled.lines

        f.send(draft)
        edited = f.wait(lambda v: v.lines[-3] == f"❯ {draft}")
        # Exact footer equality rules out stale progress as well as stale notices.
        assert edited.status == idle.status, edited.lines
        assert len(f.requests) == 1, f.requests

    print("OK: Esc before first byte, then editing restores agent identity")


if __name__ == "__main__":
    main()
