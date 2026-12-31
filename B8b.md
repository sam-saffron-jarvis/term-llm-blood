# B8b — native offline SQLite migrations

On Linux x86-64, the Blood `term-llm` executable now upgrades supported historical Go **proxy** stores to **v17** using in-process C and SQLite. The target is Go revision `721c9686607bf9bb97703061be88c7a424c90db4`. All three `db migrate` operations now run without a shell, the Go CLI, `term-llm-db-migrate`, or the provider SDK. Historical lab tools and the pinned Go migrator are still useful as test oracles. The separate Go `term-llm-provider-sdk` remains needed for the provider paths that already used it; this is not a fully Go-independent product or a port of the full Go proxy runtime. Normal startup, YAML, approvals and policy are unchanged by this offline migration work.

| Kind | Supported Go inputs | Validated output |
| --- | --- | --- |
| `proxy` | v1–v17; v1 was an acceptance schema. No unversioned proxy store or private Blood proxy conversion through this command. | v17 |
| `sessions` | Recognized versionless baseline and v0–v87. Existing private Blood CLI and Web chat conversions remain separate supported input formats. | v87 |
| `jobs` | Recognized unversioned Go layout and v1–v2. Existing private jobs conversion remains available. | v2 |

An in-range version alone is not enough. Invalid, incompatible and future schemas are refused, and even a current input must pass validation. `db init` makes a new, empty current store; `db check` is read-only and checks the current schema, SQLite integrity and foreign keys. Neither is an upgrade or a repair command. The host SQLite must support JSON expression indexes with `trusted_schema=OFF` for the proxy v10 index and later schemas. This works with SQLite 3.55.0; an older SQLite build that cannot do it is refused rather than relaxing schema trust or falling back to a helper.

## Make a validated offline copy

1. Stop every process using the source and keep it offline. Start with a consistent offline snapshot, not a copy of the main file taken from a running database. If `-wal`, `-shm` or `-journal` sidecars exist, the migration refuses the paths. Do not remove sidecars to bypass the check; obtain a consistent offline backup using the original application.
2. Use a regular, single-link source file you own with mode `0600`, absolute paths, and an owned private (`0700`) destination directory on a local filesystem with room for a copy and SQLite's temporary work. Pick a new destination name with no existing file or sidecars. In-place migration and replacement are not supported.
3. Perform the explicit one-time conversion and check the new file, for example:

   ```sh
   /absolute/path/to/term-llm db migrate proxy /absolute/private/offline.db /absolute/private/proxy-v17.db
   /absolute/path/to/term-llm db check proxy /absolute/private/proxy-v17.db
   ```

   Each successful command prints `proxy schema v17 OK`. The CLI works on an unpublished private copy and makes the new file available atomically only after migration and validation. It leaves the source unchanged. Inspect the new file and keep the original; no profile, configuration, approvals or live store is changed or switched over. A migrated database may still contain sensitive stored data. The command does not copy external configuration, keys or login files stored outside SQLite. Migration does not start a server or run any scheduled job; opening a migrated jobs database with a scheduler is a separate action that can execute due jobs.

### Proxy data and permissions

- The v2 transition intentionally **removes all v1 origin-only grants**. Their exact route and authority scope cannot be recovered safely from an origin. Caller records remain, but a caller that loses a grant has no access through that grant. Review the intended scope and regrant explicitly through the proxy's normal approval path only if warranted. Never infer or restore access from the old origin alone.
- The pinned transitions include data changes, not just new tables: affected legacy native account slots are marked as needing login instead of inheriting a login. The stored provider configuration is converted to provider families; related live route references are renamed where the pinned transition calls for it. Default display labels and timeline data are updated by the corresponding migrations. This path processes the **stored** configuration; it does not read or convert proxy YAML, consult upstreams, or recreate missing policy from another file.
- The v9 and v11 configuration edits preserve untouched JSON numeric values, including nested extensions. They do not promise identical JSON whitespace, key ordering or unchanged fields that the Go transition explicitly decodes and rewrites (such as typed client hints). The configuration decoder can refuse numbers outside its supported range, including integer tokens beyond signed 64-bit or overflowing real exponents. Such failures do not publish a new database.
- If refused, check the kind, source ownership and permissions, sidecars, destination and supported schema first. Invalid or ambiguous legacy configuration can also cause a refusal, including duplicate keys in the JSON decoded during the v9 transition or ambiguous aliases and case variants. Inspect or correct it using a compatible previous build on a separate offline copy. Do not force the schema marker, delete data to bypass validation, or widen permissions. Validation checks the migrated store, not whether every old provider, account flow, job definition or session payload can run in this port.

## Reproduce on synthetic fixtures only

Run from the standalone source directory. Use a freshly integrated candidate path, not the Go CLI. `../dbref/corpus` and `../dbref/with-go` are the campaign's read-only synthetic fixtures and independently Go-upgraded copies. Do not point these scripts at an operator database or a real profile.

Run the **unchanged** compatibility matrix with only the candidate CLI in its private executable directory:

```sh
(
  set -eu
  umask 077
  BLOOD=/absolute/path/to/candidate/term-llm
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  mkdir "$work/bin"
  cp "$BLOOD" "$work/bin/term-llm"
  chmod 700 "$work/bin/term-llm"
  python3 -B compat22/matrix.py ../dbref/corpus "$work/bin/term-llm" "$work/results"
)
```

The acceptance result is **108/108 `ok`**: 17 proxy inputs, 88 session inputs (`sessions0` is versionless), and three jobs inputs. The matrix compares schema signatures with freshly initialized current databases. It also checks source hashes, integrity, selected seeded rows, session FTS and refusal to overwrite. This is one chain per historical migration series, not 108 independent backups or a full comparison of populated data. For the separate comparison against pinned Go-upgraded copies, run:

```sh
BLOOD=/absolute/path/to/candidate/term-llm
python3 -B tests/b8b_matrix.py "$BLOOD" ../dbref/corpus ../dbref/with-go
for test in tests/test_b8b_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The pinned-copy runner compares schema and stored data, not raw database bytes. For additional populated pairs prepared independently with the pinned Go oracle, pass two distinct fixture directories and `--proxy-fixture NAME` (repeatable), with a file named `NAME` in each directory. Do not modify the checked-in or campaign-provided fixture directories.

For a direct differential, run the same behavioral assertions against the pinned Go migrator and the candidate. It tests the unchanged v1 seed for grant removal and a populated copy of v7 for account conversion, v9 route and stored-config changes, label updates, and working request indexes and timeline triggers. Each positive mode prints a hash of the synthetic input; it should match for each corresponding vintage. The test also checks a common pinned logical-content digest derived from the Go output: user rows and `sqlite_sequence`, with JSON canonicalized in rewritten fields and the two randomized values (new account ID and dirty revision token) checked for valid shape rather than byte equality. The Go migrator is **test-only** and only touches a disposable synthetic copy. B8b mode runs only the copied candidate CLI. The optional B8a control expects historical proxy upgrades to be refused without the helper, with no change to source or destination.

```sh
GO=/absolute/path/to/pinned/go/term-llm
GO_MIGRATOR=/absolute/path/to/accepted/B7a/term-llm-db-migrate
B8A=/absolute/path/to/accepted/B8a/term-llm
BLOOD=/absolute/path/to/candidate/term-llm
B8B_GO_MIGRATOR="$GO_MIGRATOR" python3 -B tests/b8b_parity.py "$GO" go
python3 -B tests/b8b_parity.py "$B8A" b8a
python3 -B tests/b8b_parity.py "$BLOOD" b8b
python3 -B tests/test_b8b_precision.py "$BLOOD" --go-helper "$GO_MIGRATOR"
```

The last command adds a decimal-aware comparison on populated v8 and v9 copies. It checks untouched numeric extensions alongside live route, rate and label changes, then verifies refusal without publication for unsupported config numbers. Without `--go-helper` the same native checks use explicit expected documents and require no oracle.
