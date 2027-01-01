#!/usr/bin/env python3
"""Developer chat uses automatic approval for a requested file write."""

import re

from guardian_fixture import ALLOW, WRITE, Guard


def test_developer_chat_auto_allow():
    with Guard(calls=[WRITE], verdicts=[ALLOW], agent="developer",
               tools="write_file", chat=True) as g:
        screen = g.chat(prompt="Please write plum to out.txt", answer=None)
        assert re.search(r"\bauto\b", g.idle), g.idle
        assert re.search(r"\bprimary\b", g.idle), g.idle
        assert "Allow write_file?" not in screen, screen[-1200:]
        assert "FINISHED" in screen, screen[-1200:]
        assert g.main and all(r.get("model") == "primary" for r in g.main), g.main
        assert [r.get("model") for r in g.reviews] == ["judge"], g.reviews
        assert (g.root / "out.txt").read_text(encoding="utf-8") == "plum"


if __name__ == "__main__":
    test_developer_chat_auto_allow()
    print("OK: developer chat shows auto and writes through Guardian without prompting")
