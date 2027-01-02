# Contributing

## Build

Use [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30) and
Clang 16 or newer on Linux x86-64. Install the development headers and
libraries for OpenSSL, libevent 2.1, Jansson 2.14+, libseccomp, libcurl 7.85+,
libyaml, libpng16, giflib 5, SQLite, and zlib. See [storage requirements](docs/storage.md#supported-inputs-and-intentional-changes)
for SQLite features. Keep the lockfile intact.

```sh
export BLOOD=/absolute/path/to/blood
(cd src && "$BLOOD" pkg fetch && "$BLOOD" pkg fetch --frozen)
./scripts/build.sh
./term-llm --help
```

On a fresh machine, the first fetch provisions the locked packages and records
local provenance; `--frozen` alone needs those receipts already present. With
the verified packages provisioned, the build produces an optimized `term-llm`
using frozen resolution. It does not run tests; `make test` does.
Use `ASK_BUILD_CACHE` to select a private build cache. The build replaces the
binary in this checkout, not the CLI installed on your `PATH`.

The build script defaults `SOURCE_DATE_EPOCH` to `0` if it is unset. This lets
Blood 0.0.30 reuse the QuickJS object despite a false positive in its C
preprocessor date/time check. For direct `blood build` invocations, set the same
value to reuse that cache. A caller-supplied epoch takes precedence; keep it
stable across builds to avoid invalidating cached objects.

### Source and artifact provenance

The Linux x86-64 Blood 0.0.30 release archive SHA-256 is
`634709a5df3dcea0b6922ad6d48c426cfe92987f1457c4a13e678ab4915cf1ab`.
The five packages in [the lockfile](src/package.lock) use `anomalyco/blood`
revision `c28f09053cb2fdabfd3bd6ee6aa8222ad3614309`.

The port follows the latest upstream Go term-llm, `origin/main`. Compare behavior
with a Go binary built from it. [Catching up with Go](CATCHING_UP.md) records how
far the port has got and how to bring it up to date; do that before porting
anything new.

Only the optional provider SDK and the test-only migration oracle are tied to a
fixed revision, `721c9686607bf9bb97703061be88c7a424c90db4` (v0.9.169), so their
builds are repeatable. It is not a porting target. With a local checkout of that
revision and Go modules already cached:

```sh
./scripts/build-provider-sdk.sh "$GO_CHECKOUT"
# Optional test oracle; keep it out of the runtime directory.
python3 tests/oracle/build.py "$GO_CHECKOUT" /absolute/path/to/private-test-bin/term-llm-db-migrate
```

The SDK is not required to build the CLI. See [Providers and transports](docs/providers.md)
for the routes that still use it.

The embedded agent profiles are generated from Go's built-in agents by
`scripts/generate/builtin_agents.py`; refresh them from the latest Go. The browser UI source
(`frontend/`), static shell (`src/internal/serveui/static/`), and shared emoji
catalog (`src/internal/emoji/catalog.json`) are mirrored directly in this
repository so Vite builds and frontend tests run standalone here.

`make` runs the Vite chat build first, so the binary always embeds the current
`frontend/`. This needs Node 24 or newer and npm; the first run, and any run after
the package files change, downloads dependencies with `npm ci`. Commit
`src/internal/serveui/assets.inc` and `licenses/WEB-NOTICES.md` if they change.
`./scripts/build.sh` skips this step and uses the checked-in assets.

To run the full web build (chat, hub, proxy and type-check) and refresh `src/internal/serveui/assets.inc` and
[frontend dependency notices](licenses/WEB-NOTICES.md):

```sh
make frontend                               # install deps if needed, run Vite, embed assets & notices
make frontend-check                         # verify checked-in assets & notices match local frontend/
npm --prefix frontend run typecheck         # TypeScript check
npm --prefix frontend run lint              # oxlint + stylelint
npm --prefix frontend run format:check      # Prettier check
npm --prefix frontend run test              # Vitest unit tests
```

To pull the latest web UI sources from an upstream Go `term-llm` checkout
(default `../term-llm`, or set `GO_CHECKOUT`), mirror them into this repository,
and rebuild locally with Vite:

```sh
make update-web                             # mirror from GO_CHECKOUT, run local Vite, update assets & notices
make update-web ARGS="--check"              # verify mirror and embedded assets match GO_CHECKOUT
make update-web ARGS="--no-build"           # mirror files only, skip npm ci / Vite
make && make test ARGS="tests/serve"        # rebuild ./term-llm and run web/serve tests
```

To refresh the other generated artifacts, run
`python3 scripts/generate/completion_tables.py "$GO_CHECKOUT"` (config keys,
curated models and tool names for shell completion; requires Go),
`python3 scripts/generate/builtin_agents.py "$GO_CHECKOUT"` (requires PyYAML),
`python3 scripts/generate/codemode_prelude.py` (from
`src/internal/codemode/prelude.js`), or
`python3 scripts/generate/emoji_catalog.py` (indexes local
`src/internal/emoji/catalog.json`, or an optional `$GO_CHECKOUT`, for native
chat; it does not download anything).

## Make and verify changes

- Name APIs, files, and tests after the task or behavior they own. Reuse the
  existing domain path rather than adding a parallel workaround or a special
  case for a fixture. Keep setup and limits in the relevant task guide.
- Preserve supported Go YAML keys, value shapes, and selection rules. Keep
  existing safety checks, restrictions, allowlists, and explicit approval
  decisions intact. Test a successful path and the relevant denial or failure
  path; verify that denied actions did not happen. Keep historical regressions.
- Prefer a focused black-box check with disposable `HOME`, XDG directories,
  config, and state; use synthetic loopback peers, never live accounts or
  services. Browser fixtures need a short private temporary path. Each new
  `tests/<area>/test_*.py` takes the absolute CLI path as its first argument, cleans up
  after itself, and finishes in under 90 seconds.

```sh
python3 -B scripts/test.py tests/config       # one area, file, or -k TEXT
python3 -B scripts/check_layout.py            # file placement and paths
./scripts/verify.sh                           # layout, native tests and every CLI test
# Add Go comparisons with a separately built reference binary:
GO_TERM_LLM=/absolute/path/to/go-term-llm ./scripts/verify.sh
```

Use Python 3.11+ for executable tests. The full `verify.sh` run requires the
provider sibling for SDK regressions and additional local prerequisites such
as a PTY and browser. Python is not needed for basic inference, but some
[agent tools](docs/agents.md) require it.

## Prove a path works without the SDK

Physically copy the CLI into an empty private directory (do not symlink it):
the optional SDK is an executable sibling of the running binary. Leave out the
SDK and the migration oracle, and use a clean environment and disposable state
with no alternative helper on `PATH`. Run the same fixture against separate
copies of the prior CLI and the latest Go CLI. Record exact invocations,
exit status, and observed requests, results, and effects; help output, a locally
configured model list, or a missing-helper error alone is not proof of native
operation. A synthetic fixture is not evidence of live provider compatibility.

Keep the existing SDK path for supported cases that are not native. Select it
before native provider I/O; a native discovery, transport, or protocol failure
must not replay the operation through the SDK, switch accounts, or bypass a
policy decision. Test the still-supported SDK case separately and assert that
rejections and failures do not cause a second attempt.

## Recover a local installation

Keep a known-good binary and matching optional helper together, separate from
the candidate. Before switching, [back up state](docs/storage.md#back-up-before-migrating)
and test the actual copied executable with `--version`, `--help` and a local
fixture. To roll back, stop all writers, restore the previous pair and its
compatible state from backup, and repeat the smoke checks. Do not open an
upgraded database with the older binary or replay uncertain tool or job effects.
