#!/usr/bin/env python3
"""Guardian transport failures deny the write without aborting the primary turn."""

from guardian_fixture import Guard, WRITE


def check_interruption(failure):
    with Guard(calls=[WRITE], verdicts=[failure]) as g:
        result = g.run()
        assert len(g.reviews) == 1, (failure, len(g.reviews))
        assert not (g.root / WRITE[1]["path"]).exists(), (failure, "write ran")
        assert result.returncode == 0, (failure, result.returncode, result.stderr)
        assert "FINISHED" in result.stdout, (failure, result.stdout, result.stderr)
        assert any(m.get("role") == "tool" for m in g.main[-1]["messages"]), (
            failure, "primary model did not receive a tool receipt"
        )


def test_truncated_review():
    check_interruption("TRUNCATED")


def test_http500_review():
    check_interruption("HTTP500")


if __name__ == "__main__":
    test_truncated_review()
    test_http500_review()
    print("OK: interrupted Guardian reviews fail closed and primary turns finish")
