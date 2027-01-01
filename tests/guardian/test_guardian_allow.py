#!/usr/bin/env python3
"""A fresh headless ask approves one requested write via Guardian."""

from guardian_fixture import ALLOW, WRITE, Guard


def test_default_allow():
    with Guard(calls=[WRITE], verdicts=[ALLOW]) as g:
        result = g.run()
        assert result.returncode == 0, (result.stdout, result.stderr)
        # Pinned Go plain ask prints tool status before the final answer.
        assert result.stdout.strip().splitlines()[-1:] == ["FINISHED"], result.stdout

        _, args = WRITE
        assert (g.root / args["path"]).read_text(encoding="utf-8") == args["content"]
        assert len(g.reviews) == 1, len(g.reviews)
        assert g.reviews[0]["model"] == "judge", g.reviews[0]["model"]
        assert g.main and all(req["model"] == "primary" for req in g.main)

        receipts = [msg for msg in g.main[-1]["messages"] if msg["role"] == "tool"]
        assert len(receipts) == 1, receipts


if __name__ == "__main__":
    test_default_allow()
