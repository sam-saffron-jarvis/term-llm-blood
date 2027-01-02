# Session history, backups, and offline database upgrades

## Save and inspect local history

History is enabled by default and shares Go `term-llm`'s canonical SQLite v87 WAL database at `$XDG_DATA_HOME/term-llm/sessions.db` (default `~/.local/share/term-llm/sessions.db`). Override the path with `sessions.path` in YAML or `--session-db PATH`; disable reading and saving with `--no-session` or `sessions.enabled: false`. New directories are created with mode `0700` and new databases with mode `0600`; historical Go `sessions.db` files (v0–v86) migrate automatically to v87 on open, and legacy private Blood stores remain readable. Go and Blood CLIs can read, search, resume, and append to the same `sessions.db` interchangeably.

```sh
term-llm chat
term-llm sessions list
term-llm sessions show --json '#1'
term-llm sessions search example
term-llm sessions export '#1' ./transcript.md
term-llm chat --resume='#1'
```

Use `--session-db PATH` to target an isolated database instead of the default path. Use a session number, `#number`, full ID, or unique ID prefix. Bare `--resume` or `-r` picks the most recent session; a failed lookup does not start a new one. Ordinary resume restores dialogue under the current policy, not past tool calls, results, or approvals. See [agents and continuity](agents.md#resume-a-working-conversation-safely) for opt-in operational recovery.

Local history records bounded visible questions and answers, attempted tool names, and session metadata, not hidden reasoning, attachments, raw tool payloads, or approvals. Redaction is not a guarantee: keep secrets out of prompts and session names. Search is literal and folds only ASCII case. The store is capped at 4 GiB and does not automatically expire old sessions. Exports write visible dialogue to new private files without overwriting; `.html` and `.htm` produce inert HTML.

`sessions list`, `show`, `search`, and `export` work directly on the shared Go v87 `sessions.db` (including active WAL sidecars) as well as isolated snapshots. Inspection uses the saved display text, not provider-expanded prompts; it omits embedded attachment bodies and internal steering and context. It can show unfinished dialogue and name-only tool summaries without making unfinished conversations resumable. Completed Go sessions (including those with settled tool calls, tool results, reasoning, and system prompts) can be searched, inspected, resumed, and appended cleanly without disturbing existing rows or failing Go's `doctor --only db`. Records that cannot be projected are never deleted by inspection.

## Chat session controls

- `/new` and `/clear` switch to a fresh transcript without deleting the old saved one.
  Like Go, they do not prompt for confirmation on a safe switch. Native chat opens the
  next durable session on its first saved turn. It refuses to switch while work or
  queued input is pending, while a draft or attachment would be lost, or if a
  configured store failed to save a successful turn. Export an unsaved conversation
  before leaving chat. With storage disabled, clearing an in-memory transcript does
  not create a database.
- `/save` joins words with hyphens; `/title` keeps literal interior spaces. Both
  reject unsafe controls and credential-like names. The legacy store exposes one
  title. `/autotitle` explicitly requests a bounded, redacted excerpt of saved
  dialogue from a configured, allowed fast model on the current provider. It does not
  use attachments or tool output, execute tools, change providers, or save the
  auxiliary exchange. It updates the displayed title only on a valid response. Native
  chat does not yet persist separate generated title fields or implement Go's
  background title generation, custom terminal title formats, tmux, or Ghostty title
  integration. Refusal handover updates the chat footer immediately; terminal
  title updates and provider-triggered background titles are not available.
- `/export [path]` defaults to `chat-export-YYYY-MM-DD_HH-MM-SS.md` (UTC). Markdown
  keeps native chat's plain transcript headings and failed-turn labels. It omits
  embedded file bytes, tool traces, system prompts, and reasoning. The destination
  must be new; the private (0600) file is created without following a destination
  symlink or replacing a file. As in Go, a refusal-handover event is not exported.
- `/resume` accepts a session number, ID, or unambiguous prefix. The browser supports
  preview, search, sorting, and switching without replaying tools or carrying consent.
  It does not delete sessions. The legacy status filter distinguishes the current path
  from saved transcripts; it cannot recover historical error states. Operational
  continuity targets still require a validated `chat --resume`. In-process saved
  dialogue normally uses the current launch route and permissions. A conversation
  with a saved refusal handover restores its saved provider and model without
  restoring new tool grants.
- The native chat store commits a refusal handover when the turn settles, not at
  the live boundary as in Go. It keeps the provider and event even if the target
  refuses or the turn is cancelled, but an abrupt exit before settlement can lose
  the handover. With no target answer it stores a local failed-turn placeholder;
  that placeholder is not sent back to chat providers. The native chat projection
  does not store complete structured tool history or split usage by model.
- `/tree` shows saved related paths and copies a completed turn prefix into a new
  branch. `p` switches between paths and branch points; in an unbranched session the
  completed-turn picker opens directly. Branch edges are recorded with the copied
  rows, and the source remains unchanged. Older Blood branches without a recorded edge
  are not guessed. Native branching here has completed-turn anchors, not Go's
  arbitrary message/tool anchors, path-note dialog, or background active-run
  navigation.

### Related paths and private questions

- `/fork [message]` copies the latest completed saved prefix (or the current undone
  prefix), leaves the original intact, and sends the optional message in the new path.
  `/thread [message]` opens **Start a New Path**; **Start clean** starts from an empty
  prefix, and cancellation creates nothing. Both need Blood's explicit session
  database and a settled turn. No approvals, workers, or live tools move to the new
  path. Unlike Go's model-generated, persisted path notes, Blood's optional thread
  notes are bounded, filtered dialogue excerpts, optionally matched to a focus phrase.
  They stay in memory, are reference material rather than instructions, and are only
  sent on the selected provider/model route.
- `/undo` and `/redo` require separately confirmed `/continuity on`. Go changes the
  stored transcript and normally restores undone text to the composer. Blood moves a
  durable view cursor without deleting transcript rows or pre-filling potentially
  sensitive text. File effects remain. Undo cannot cross the compacted boundary;
  sending from an undone path forks instead of rewriting the original.
- `/compact` and `/compact soft` condense older context and preserve at least the
  latest two exchanges. `/compact hard` replaces the whole active context with bounded
  excerpts, without keeping raw turns or tool pairs. Both require continuity and run
  locally; they do not contact a provider or change the visible transcript. Blood
  still accepts `/compact GUIDANCE` for locally focused soft compaction. Go can ask
  the model or provider to compact.
- `/side [question]` opens a private, tool-free helper on the selected route. It uses
  bounded filtered dialogue (without attachments, tool data, or raw reasoning), and
  side follow-ups and drafts stay only in memory in that chat. Side answers are not
  saved or appended to the main conversation. With Blood's foreground transfer, a
  `/side` submitted during a main reply waits for the reply to finish. Opaque
  CLI-agent routes are refused when Blood cannot guarantee isolation. Ctrl+Y copies
  the latest side answer, not the main conversation; side mouse selection is not
  implemented.

## Back up before migrating

1. Stop **every** process using the source and keep it offline. Use the original application or SQLite's backup mechanism on the quiescent store to obtain a consistent snapshot. Never copy just the main file from a running SQLite database. If you find `-wal`, `-shm`, or `-journal` files, don't delete them to bypass the check. Recover with the original application and take a fresh, consistent offline backup.
2. Keep the original and a known-good backup. Work from a separate private source copy. Use absolute paths, an owned, regular, single-link source file with mode `0600`, and an owned destination directory with mode `0700`. Use a local filesystem with room for another full copy and SQLite's temporary work. Choose a new output path with no file or sidecars at that name. Don't use symlinks or aliases to a live store.
3. Migrate and check the output before deliberately selecting it in an isolated setup. For example:

   ```sh
   term-llm db migrate sessions /absolute/private/source.sqlite3 /absolute/private/sessions-v87.sqlite3
   term-llm db check sessions /absolute/private/sessions-v87.sqlite3
   ```

   Both commands report `sessions schema v87 OK` on success. The migrator works on a private temporary copy and publishes a separate file only after validation; it cannot overwrite an output or change the source, config, permissions, or approvals. `db check` is read-only and checks the **current** schema, integrity, and foreign keys. `db init` creates an empty current store at a new path. Neither checks whether all legacy payloads will run, and neither repairs or upgrades old files.

A database copy does not include external keys, login state, operator configuration, assets, or separate companion stores. Back up those separately as appropriate and keep all copies private. Use isolated home and XDG data directories and separate proxy state when testing. Do not start a scheduler against a migrated jobs database to inspect it: queued or due jobs can execute. Migration itself never starts a service or runs a job.

## Supported inputs and intentional changes

The offline upgrade targets Go revision `721c9686607bf9bb97703061be88c7a424c90db4` (term-llm v0.9.169). All three kinds run in-process, without the Go CLI, a migration companion, or the provider SDK. This is separate from [provider transport](providers.md) and does not imply full Go runtime parity. The supported Linux x86-64 setup was validated with SQLite 3.55.0. Sessions require FTS5 and window functions, including FTS5 trigger operations with `trusted_schema=OFF`; proxy requires JSON expression indexes usable with that same setting. An unsuitable SQLite build is not a reason to relax schema trust.

| Kind | Supported inputs | Output |
| --- | --- | --- |
| `sessions` | Recognized versionless Go baseline and v0–v87; supported older private CLI and Web history use separate conversion paths. | v87 |
| `proxy` | Go v1–v17. No unversioned or private port-format proxy conversion through `db migrate`. | v17 |
| `jobs` | Recognized unversioned Go layout and v1–v2; supported private jobs layouts. | v2 |

- **Sessions:** Go input needs the baseline `sessions` and `messages` rowid tables and keys, zero application and user-version pragmas, and either no marker for the recognized baseline or the expected `schema_version` layout. An early single-column marker may be empty or repeat the same integer; from v49 onward the marker must be a single valid row with `id=1`. Invalid, conflicting, negative, or future versions and unexpected schema objects are refused. Historical transitions backfill session numbers, counters, and activity timestamps, and the Go migration checks the external-content FTS index against the transcript before publication. It is not a session merge: table rebuilds may not reserve deleted high-water message IDs, retired side sessions and dependent data are removed, competing steering queues are refused rather than merged, and retired push candidates are not delivered. Migrated attribution is not device ownership.
- **Proxy:** The v2 transition removes **all v1 origin-only grants**. Caller records survive but their former access cannot be inferred safely. Review the intended scope and explicitly regrant through normal proxy approvals only if warranted. The pinned transitions rewrite stored provider and route data where needed and can mark legacy account slots as needing login; they do not convert proxy YAML, contact upstreams, or infer missing policy. Rewrites preserve untouched JSON numeric values, not whitespace or key order. Ambiguous legacy aliases or case variants, duplicate keys in affected legacy JSON, and unsupported numeric ranges can cause refusal.
- **Jobs and other stores:** Validated jobs data is not permission to run it. `memory` uses Go's default `$XDG_DATA_HOME/term-llm/memory.db` (default `~/.local/share/term-llm/memory.db`) in WAL mode and auto-migrates historical Go v0–v11 memory stores to v12 on open. `serve proxy` uses `proxy.db` in its state directory (auto-migrating Go v1–v16 to v17 on startup), and `serve web` shares `$XDG_DATA_HOME/term-llm/sessions.db` (and `jobs_v2.db` for scheduled jobs). `db migrate` handles offline copy-based migration for `sessions`, `proxy`, and `jobs`; it does not migrate unrelated standalone Go stores (`filetrack`, `hub`, `live/classify`, `extensions`).

## Recover from a refusal or roll back

Check the kind, path, ownership and modes, sidecars, destination, SQLite capabilities, and supported schema before retrying with a fresh offline copy. Even a database with the current version marker must validate. For a damaged snapshot or ambiguous legacy data, use a compatible previous application to inspect a separate offline copy or start again from a known-good backup. Don't edit markers, remove sidecars, drop data to pass validation, or broaden permissions. `db check` is not a search-index repair tool or a general integrity audit of stored payloads.

If testing the upgraded copy fails, stop all readers and writers before switching back. Reopen an untouched backup with the application version that last wrote that format, using its matching configuration or external state as needed. Never assume an earlier version can reopen a newer store: starting some services on an older private store can itself upgrade that store. Keep the original backup separate from the test and preserve any newer copy if it contains work you need to recover. No automatic live cutover or rollback is provided.

## Reproduce compatibility checks with synthetic data

Never use operator databases or profiles. From the standalone source directory, use an absolute executable path; for the native-only check, put **only** a physical copy of the candidate in the private executable directory. The [compatibility matrix](../tests/oracle/matrix.py) compares migrated stores with fresh native stores, checking schema, integrity, selected rows, source preservation, and refusal to overwrite. Supply a read-only synthetic corpus:

```sh
(
  set -eu
  umask 077
  corpus=/absolute/path/to/synthetic-corpus
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  mkdir "$work/bin"
  cp /absolute/path/to/candidate/term-llm "$work/bin/term-llm"
  chmod 700 "$work/bin/term-llm"
  python3 -B tests/oracle/matrix.py "$corpus" "$work/bin/term-llm" "$work/results"
  cat "$work/results/report.json"
)
```

The corpus has 88 session starts (versionless and v1–v87), 17 proxy starts, and three jobs starts. These are synthetic migration chains, not 108 independent user backups. To regenerate them in scratch space, pass the pinned clean Go tree, a new corpus directory, and a test-only migrator to [the corpus builder](../tests/oracle/corpus.py), in that order. [The oracle builder](../tests/oracle/build.py) takes the pinned tree and a scratch output path; it uses overlays and cached modules, without writing to the Go checkout. Never run the oracle on operator data.

- For a logical comparison against independently Go-upgraded copies, pass the absolute native executable, original corpus directory, and Go-upgraded directory to the [cross-kind comparison](../tests/parity/proxy_matrix.py) and [session comparison](../tests/parity/sessions_matrix.py), in that order. The cross-kind comparison also accepts `--proxy-fixture NAME` for a populated pair in separate directories. Compare logical data and schema, not raw SQLite bytes.
- Pass the candidate and corpus directory to the [populated session cases](../tests/parity/sessions_variants.py) for additional historical backfills. The [session data-journey](../tests/migrate/test_sessions_journey.py), [private conversion](../tests/migrate/test_sessions_private.py), [proxy policy](../tests/migrate/test_proxy_policy.py), [proxy precision](../tests/migrate/test_proxy_precision.py), and [copy refusal](../tests/migrate/test_stores_copy.py) regressions take the absolute candidate path as their first argument. The precision test optionally takes `--go-helper` followed by the pinned oracle path.
- The [session](../tests/parity/sessions_parity.py) and [proxy](../tests/parity/proxy_parity.py) differential drivers describe their candidate, pinned oracle, and older negative-control modes in `--help`. The [Go/Blood interchange](../tests/migrate/test_go_interchange.py), [session](../tests/migrate/test_stores_session_exchange.py), [Web](../tests/migrate/test_stores_web_exchange.py), and [proxy](../tests/migrate/test_stores_exchange.py) exchange tests use `GO_TERM_LLM` to name the pinned second executable and use synthetic loopback peers for bidirectional checks. No oracle is a runtime dependency.

The port does not yet implement Go's `memory freshen`, `memory consolidate`,
`memory images`, `memory fragments sync`, `memory search --embed-provider`, or
the `--insights` and `--embed` / `--embed-provider` phases of `memory mine`
(`--insights` and `--embed-provider` fail before calling a provider; the default
`--embed` warns on stderr and skips). They add no handover path to Blood's
existing local memory-store commands.
