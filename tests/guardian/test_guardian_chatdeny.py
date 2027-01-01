#!/usr/bin/env python3
"""An explicit Guardian denial must not offer a manual override in chat."""

from guardian_fixture import DENY, WRITE, Guard


def test_chatdeny():
    with Guard(calls=[WRITE], verdicts=[DENY], chat=True) as g:
        # No manual answer: the model must continue after Guardian's decision.
        history = g.chat()
        assert "FINISHED" in history, history
        assert "Guardian: denied: Not authorized." in history, history
        assert "Allow write_file?" not in history and "y/n" not in history, history
        assert not (g.root / WRITE[1]["path"]).exists(), "denied write created a file"
        assert len(g.reviews) == 1, g.reviews

        receipts = [m for m in g.main[-1]["messages"] if m["role"] == "tool"]
        assert any("denied" in m["content"].lower() for m in receipts), receipts


if __name__ == "__main__":
    test_chatdeny()
    print("OK: chat continues after one visible Guardian denial without an override or write")
