#!/usr/bin/env python3
"""Guardian timeout fails closed and lets the primary model finish."""

import re

from guardian_fixture import Guard, WRITE


def test_timeout():
    with Guard(calls=[WRITE], verdicts=["STALL"],
               config="guardian:\n  timeout_seconds: 1\n") as g:
        result = g.run()

        assert not (g.root / WRITE[1]["path"]).exists(), "timed-out review allowed a write"
        assert len(g.reviews) == 1, f"expected one review attempt, got {len(g.reviews)}"
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert "FINISHED" in result.stdout, result.stdout
        assert len(g.main) == 2, f"expected two primary rounds, got {len(g.main)}"
        receipts = [msg.get("content", "") for msg in g.main[-1]["messages"]
                    if msg.get("role") == "tool"]
        assert len(receipts) == 1, receipts
        assert re.search(r"\b(?:timeout|timed out|deadline exceeded)\b",
                         str(receipts[0]), re.IGNORECASE), receipts


if __name__ == "__main__":
    test_timeout()
    print("OK: Guardian timeout blocks the write without retry and the primary model finishes")
