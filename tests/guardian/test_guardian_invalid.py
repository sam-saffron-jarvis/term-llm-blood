#!/usr/bin/env python3
"""A26 rejects invalid persistent and CLI approval modes before provider HTTP."""

from guardian_fixture import Guard


def main():
    cases = (
        ("approval.default_mode", "yolo", "approval:\n  default_mode: yolo\n", ()),
        ("ask.approval_mode", "atuo", "ask:\n  approval_mode: atuo\n", ()),
        ("approval", "always", "", ("--approval", "always")),
    )
    for field, value, config, cli in cases:
        with Guard(config=config, cli=cli) as g:
            result = g.run()
            output = result.stdout + result.stderr
            assert result.returncode != 0, (field, value, output)
            assert field in output.lower() and "expected prompt or auto" in output.lower(), (field, value, output)
            assert not g.main and not g.reviews, (field, value, g.main, g.reviews)
            assert not (g.root / "out.txt").exists(), (field, value)


if __name__ == "__main__":
    main()
    print("OK: A26 invalid approval modes fail before HTTP or tool writes")
