#!/usr/bin/env python3
"""Explicit auto approval reviews each shell append independently."""

import json

from guardian_fixture import ALLOW, DENY, SHELL, Guard


def test_explicit_auto_shell_allow_then_deny():
    prompt = "Use the shell to append x to count.txt twice, in two separate commands."
    with Guard(
        calls=[SHELL, SHELL],
        verdicts=[ALLOW, DENY],
        tools="shell",
        cli=("--approval", "auto"),
    ) as g:
        result = g.run(prompt=prompt)
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert len(g.reviews) == 2, f"Expected two reviews, got {len(g.reviews)}"
        assert prompt in json.dumps(g.reviews[0]["messages"]), "Missing user authorization"
        assert (g.root / "count.txt").read_bytes() == b"x", "Expected exactly one append"


if __name__ == "__main__":
    test_explicit_auto_shell_allow_then_deny()
