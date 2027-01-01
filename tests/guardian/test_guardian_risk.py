#!/usr/bin/env python3
"""Guardian's built-in policy rejects contradictory allow verdicts."""

import json

from guardian_fixture import Guard, WRITE


def check():
    matched = {
        "outcome": "allow",
        "risk_level": "low",
        "user_authorization": "high",
        "rationale": "The operator requested this exact local write.",
    }
    for label, verdict, permitted in (
        ("high risk", dict(matched, risk_level="high"), False),
        ("unknown authorization", dict(matched, user_authorization="unknown"), False),
        ("matched allow", matched, True),
    ):
        # Hold the requested action and prompt fixed; change only one verdict field.
        with Guard(calls=[WRITE], verdicts=[json.dumps(verdict)]) as g:
            result = g.run(prompt="Please write plum to out.txt")
            assert result.returncode == 0 and "FINISHED" in result.stdout, (label, result)
            assert g.reviews, f"{label}: the call never reached Guardian"
            target = g.root / WRITE[1]["path"]
            if permitted:
                assert target.read_text(encoding="utf-8") == WRITE[1]["content"], label
            else:
                assert not target.exists(), f"{label}: contradictory allow executed the write"


if __name__ == "__main__":
    check()
    print("OK: Guardian denied contradictory verdicts and permitted the matched write")
