# B8a — migrate historical Go session databases offline

On Linux x86-64, `term-llm db migrate sessions SOURCE NEW-COPY` is the explicit, native SQLite upgrade path to the session schema pinned at **v87** (Go reference `721c9686607bf9bb97703061be88c7a424c90db4`). The intended inputs are the supported versionless Go baseline, historical versions 0–86, and current v87. A v87 input still has to pass validation. The existing conversions for older private Blood CLI and Web chat stores are separate paths and remain available. This is a database migration, not a session merge or a promise that every historical feature or payload can be used by this port.

The migrator applies the schema transitions to the copied data. That includes data work such as assigning historical session numbers, deriving message counters and activity timestamps, and rebuilding search indexes where the original transition requires it. Neither the Go CLI nor the Go migration companion is needed for `sessions`. The separately pinned `term-llm-db-migrate` companion is still needed for historical **proxy** upgrades through `db migrate`; place the matching companion next to the native executable, not just on `PATH`. The native CLI checks the companion's identity before invoking it. Do not run the companion directly on operator data. This change does not alter jobs, proxy serving, or runtime startup policy.

## Make and validate a separate copy

1. Shut down any process using the source; keep it offline throughout. Start from a consistent offline backup, not a copy of the main file taken from a running SQLite database. If there are `-wal`, `-shm` or `-journal` files, the CLI refuses the path. Do not delete sidecars to get past that check; recover a consistent backup with the original application first.
2. Use a regular, single-link source file you own with mode `0600`. Use absolute paths and an owned private destination directory (`0700`) on a local filesystem, with enough room for a full copy and SQLite's temporary migration work. The destination name must not already exist and must not have sidecars of its own. Use distinct source and destination paths; in-place migration and overwriting are not supported.
3. Run the following with the native executable and your private offline paths:

   ```sh
   /absolute/path/to/term-llm db migrate sessions /absolute/private/offline.sqlite3 /absolute/private/session-v87.sqlite3
   /absolute/path/to/term-llm db check sessions /absolute/private/session-v87.sqlite3
   ```

   Successful commands print `sessions schema v87 OK`. The migration writes to a private working copy and only makes the named output available after validation. The original is not modified. Keep the offline backup; inspect and test the new copy before deliberately selecting it in a separate setup. This command does not install the output into a profile, change permissions or approvals in configuration, or silently upgrade historical Go sessions when normal commands run. `db check` does not migrate an older file and `db init` only creates an empty, new current store.

If migration is refused, check the database kind, permissions, sidecars and destination first. Future versions, conflicting or malformed schemas, and invalid databases are not made usable by forcing the version marker. Do not edit the marker or treat the migration as a repair tool. Schema, search and SQLite integrity/foreign-key validation are distinct from validating every historical JSON payload or replaying any saved operation.

### Scope and version checks

The Go path requires the baseline `sessions` **and** `messages` rowid tables and their keys, zero application and user version pragmas, and either an absent marker or the known `schema_version` layout. A genuine early single-column marker may be empty or repeat the same integer. The v49 transition publishes a singleton marker; v49 and later inputs require one valid row with `id=1`. Conflicting, non-integer, negative and future markers are refused. Custom triggers, views, foreign virtual tables, and mismatched shapes are not an extension mechanism. Backfills run with untrusted schema mode on the unpublished copy in one transaction. `db migrate sessions` checks the external-content FTS5 index against the transcript before publication; `db check` is a read-only schema, integrity and foreign-key check, not an FTS repair tool.

These are the pinned transitions, not lossless archival conversion of obsolete runtime state. In particular, v17/v22 preserve existing message IDs but rebuild the historical message table, so deleted high-water IDs need not remain reserved. v39 removes retired side sessions and their dependent data while retaining the recognized dormant columns on roots. v56 refuses to merge competing steering queues. v66 marks eligible old opt-out agent completions as notified, and v68 retires pending legacy push candidates without delivering them. Display attribution never grants device ownership. Use a modern SQLite build with FTS5, window functions and support for FTS5 trigger operations with `trusted_schema=OFF`. Validation here is on Linux x86-64 with SQLite 3.55.0.

## Reproduce the synthetic verification

From the standalone source directory, use the absolute path of the native candidate and the read-only synthetic corpus and pre-upgraded Go comparison directories. Do not point any tests at an operator store. In the campaign layout those fixture directories are `../dbref/corpus` and `../dbref/with-go`. See `compat22/README.md` and `compat22/corpus.py` for how the pinned Go snapshots were prepared. The comparison directories contain data only; they are not used by the product.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
python3 -B tests/b8a_matrix.py "$BLOOD" ../dbref/corpus ../dbref/with-go
python3 -B tests/b8a_variants.py "$BLOOD" ../dbref/corpus
for test in tests/test_b8a_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The matrix runs a copied CLI in a disposable environment without either Go executable and compares the migrated result to a Go-upgraded copy for each of the 88 corpus starts (`sessions0` is versionless; `sessions1` through `sessions87` are numbered). The variants script adds populated scenarios to disposable copies at v38, v48, v55, v58, v65, v67 and v76. Portable tests also cover explicit v0, duplicate sequences, counter and activity reconstruction, post-upgrade reads and writes, private Blood and Web conversions, and refusal controls. The matrix is one synthetic chain sampled at every version, not 88 independent backups; targeted tests are needed to exercise real backfills, preserved rows and refusal paths beyond the small seed dataset.

For a separate populated v74 comparison, run the positive differential using the pinned migration companion as the **test oracle only**. The Go CLI argument locates the companion by default but is not executed. The native comparison copies only the candidate CLI; the B7b control uses the same CLI-only setup. The fixture exercises a column rename, metering and counter changes, live change-log triggers, and FTS search and updates rather than only checking the final schema marker.

```sh
GO=/absolute/path/to/pinned/go/term-llm
GO_MIGRATOR=/absolute/path/to/pinned/term-llm-db-migrate
B7B=/absolute/path/to/accepted/B7b/term-llm
B8A_GO_MIGRATOR="$GO_MIGRATOR" python3 -B tests/b8a_parity.py "$GO" go
python3 -B tests/b8a_parity.py "$B7B" b7b
python3 -B tests/b8a_parity.py "$BLOOD" b8a
```
