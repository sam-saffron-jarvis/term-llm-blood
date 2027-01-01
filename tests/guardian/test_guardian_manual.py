#!/usr/bin/env python3
"""Explicit chat prompt approval overrides the global auto setting."""

from guardian_fixture import Guard


def test_manual():
    for answer in ("y", "n"):
        with Guard(
            config="approval:\n  default_mode: auto\n",
            cli=("--approval", "prompt"),
            chat=True,
        ) as g:
            screen = g.chat(answer=answer)
            assert "Allow write_file?" in screen, screen[-1500:]
            assert not g.reviews, (answer, g.reviews)
            output = g.root / "out.txt"
            if answer == "y":
                assert output.read_bytes() == b"plum"
            else:
                assert not output.exists(), "declined write unexpectedly ran"


if __name__ == "__main__":
    test_manual()
