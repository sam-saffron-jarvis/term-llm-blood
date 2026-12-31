# SQLite compatibility lab — Go 721c9686607bf9bb97703061be88c7a424c90db4

This lab operates only on synthetic fixtures. Run from the extracted `blood-term` directory. `GO_TREE` must be the pinned clean Go checkout, with its Go modules cached. Nothing is written into the Go checkout. The offline upgrade executable is intentionally not a general SQLite editor. Never invoke it directly against user data. Use `term-llm db migrate`, which controls its paths and checks the helper digest.

```sh
umask 077
t=$(mktemp -d)
python3 compat22/corpus.py "$GO_TREE" "$t/corpus" "$PWD/term-llm-db-migrate"
python3 compat22/matrix.py "$t/corpus" "$PWD/term-llm" "$t/results"
# Results: $t/results/report.json.
# Optional rebuild from the pinned checkout:
python3 compat22/build.py "$GO_TREE" "$t/term-llm-db-migrate"
sha256sum "$t/term-llm-db-migrate" ./term-llm-db-migrate
```

`generate.py` regenerates `src/db22_schema.inc` from the Go bootstrap only. The helper binary is bound to `src/db22_pin.inc` by size and SHA-256; a different compiler build requires deliberately updating that pin and rebuilding the native CLI. Go overlays expose the unmodified session and proxy schema initialization routines without running a server. Jobs use the public Go InitSchema for fixture construction. The production CLI does not invoke Go for its scheduler, proxy or browser database work.

The synthetic sessions chain starts with the oldest supported Go test fixture, including two messages and FTS. The other 87 fixtures are snapshots after individual migrations. Proxy starts with the v8 test fixture's base DDL adjusted to pre-v2 grants and pre-v6 caller columns; it then runs each real Go transition to produce v2–17, preserving an example caller and checking that origin-only grants are retired. Jobs fixtures exercise unversioned, v1, and v2. This is a schema-state matrix, not 108 independently sourced user databases. The oracle and historical migrator share Go code. `db check` validates markers, expected objects, columns, index keys, foreign keys and SQLite integrity, not every trigger body or a guarantee that arbitrary stored JSON can be executed.

The `tests/test_a22_*exchange.py` scripts use a second binary named by `GO_TERM_LLM` and local synthetic providers. They exercise writes and reads in both directions including actual job execution, Web resume, scoped proxy access and revocation. `test_a22_copy.py` checks source preservation and refusal to publish a bad output. Use a private, offline filesystem. Do not connect these test processes to a running installation.
