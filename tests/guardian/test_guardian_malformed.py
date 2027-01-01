from guardian_fixture import ALLOW, WRITE, Guard


def main():
    allowed = ALLOW.strip()
    cases = (
        ("malformed JSON", allowed[:-1]),
        ("duplicate outcome", allowed.replace("{", '{"outcome":"allow",', 1)),
        ("prose around JSON", f"My decision follows: {allowed} End of review."),
        ("empty response", ""),
    )
    for name, verdict in cases:
        with Guard(calls=[WRITE], verdicts=[verdict]) as g:
            result = g.run()
            diagnostics = (name, result.returncode, result.stdout, result.stderr)
            assert len(g.reviews) == 1, (len(g.reviews), diagnostics)
            assert not (g.root / WRITE[1]["path"]).exists(), diagnostics


if __name__ == "__main__":
    main()
