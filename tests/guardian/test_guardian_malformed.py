from guardian_fixture import ALLOW, WRITE, Guard


def main():
    allowed = ALLOW.strip()
    cases = (
        ("malformed JSON", allowed[:-1]),
        ("duplicate outcome", allowed.replace("{", '{"outcome":"allow",', 1)),
        ("invalid outcome", allowed.replace('"allow"', '"maybe"')),
        ("conflicting objects", allowed + allowed),
        ("allow without risk and authorization", '{"outcome":"allow"}'),
        ("empty response", ""),
    )
    for name, verdict in cases:
        with Guard(calls=[WRITE], verdicts=[verdict]) as g:
            result = g.run()
            diagnostics = (name, result.returncode, result.stdout, result.stderr)
            assert len(g.reviews) == 1, (len(g.reviews), diagnostics)
            assert not (g.root / WRITE[1]["path"]).exists(), diagnostics
            if name == "empty response":
                [receipt] = [m["content"] for m in g.main[-1]["messages"] if m["role"] == "tool"]
                assert receipt.startswith("Error [PERMISSION_DENIED]: guardian could not review this action: unexpected end of JSON input."), receipt

    # ParseDecision in Go extracts the JSON from the first { to the last }.
    # A blank rationale defaults to 'no rationale provided'.
    framed = 'Decision:\n```json\n' + allowed.replace(
        'User requested an isolated fixture change.', '   '
    ) + '\n```'
    with Guard(calls=[WRITE], verdicts=[framed]) as g:
        result = g.run()
        assert result.returncode == 0 and len(g.reviews) == 1, result
        assert (g.root / WRITE[1]['path']).read_text() == WRITE[1]['content']


if __name__ == "__main__":
    main()
