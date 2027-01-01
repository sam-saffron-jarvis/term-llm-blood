import re

from guardian_fixture import Guard


def test_invalid_policy_falls_back_to_prompt():
    policy = "missing-a26-policy.md"
    with Guard(config=f"guardian:\n  policy_path: {policy}\n", chat=True) as g:
        screen = g.chat(answer="n")
        assert re.search(r"warning:.*guardian.*unavailable", screen, re.I), screen
        assert "check policy" in screen and policy not in screen, screen
        assert re.search(r"\by/n\b", screen, re.I), screen
        assert "FINISHED" in screen, screen
        assert not re.search(r"\bauto\b", g.idle, re.I), g.idle
        assert not g.reviews, g.reviews
        assert not (g.root / "out.txt").exists()


if __name__ == "__main__":
    test_invalid_policy_falls_back_to_prompt()
