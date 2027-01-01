"""Headless approval flags override the persisted approval mode."""

from guardian_fixture import ALLOW, WRITE, Guard

PROMPT_CONFIG = "approval:\n  default_mode: prompt\n"


def check(config, cli, expect_auto):
    with Guard(calls=[WRITE], verdicts=[ALLOW], config=config, cli=cli) as g:
        result = g.run()
        assert result.returncode == 0 and "FINISHED" in result.stdout, (
            config, cli, result.returncode, result.stdout, result.stderr
        )
        output = g.root / "out.txt"
        if expect_auto:
            assert len(g.reviews) == 1, (config, cli, g.reviews)
            assert output.read_text() == "plum", (config, cli)
        else:
            assert not g.reviews, (config, cli, g.reviews)
            assert not output.exists(), (config, cli)


def main():
    # The same unmatched write is reviewable and succeeds in fresh auto mode.
    check("", (), expect_auto=True)
    check(PROMPT_CONFIG, (), expect_auto=False)
    for cli in (("--auto",), ("--approval", "auto")):
        check(PROMPT_CONFIG, cli, expect_auto=True)


if __name__ == "__main__":
    main()
