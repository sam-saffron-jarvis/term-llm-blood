# Repository guidelines

This is a port of the Go [term-llm](https://github.com/term-llm/term-llm) to
Blood. The goal is a tidy, maintainable port that stays true to the original:
same commands, same configuration, same behavior, and the same package layout.

Read [PHILOSOPHY.md](PHILOSOPHY.md) first. It ranks what matters, and when two
goals conflict the earlier one wins.

## Porting rules

- **Go decides behavior.** Read the Go code before you port or fix something.
  A checkout usually sits at `../term-llm`. Treat it as read-only, and read the
  pinned revision in [CONTRIBUTING.md](CONTRIBUTING.md#source-and-artifact-provenance)
  (`git -C ../term-llm show <rev>:<path>`), because its working tree moves on.
- **Put code where Go puts it.** Go's `internal/mcp` is `src/internal/mcp` here.
  [PACKAGES.md](PACKAGES.md) maps every directory; search it first.
- **Document differences.** If the port must differ from Go, say so in the
  matching guide under `docs/`.
- **Prefer Blood to C.** Add C only for something Blood cannot do yet, and keep
  it beside the Blood code that calls it.

## Layout

| Path | Contents |
| --- | --- |
| `src/cmd/` | `main`, dispatch and help. `main` is in `root.blood` |
| `src/internal/<package>/` | Everything else, with Blood, C and headers together |
| `frontend/` | Mirrored Preact/TypeScript web UI, Vite configs and tests |
| `src/macos/` | Linux API shims for macOS |
| `src/vendor/` | Third-party C. Do not edit |
| `src/package.blood` | Package manifest: FFI symbols and C sources |
| `tests/<area>/test_*.py` | Tests that run the built CLI |
| `tests/support/` | Drivers and fixtures those tests import |
| `tests/parity/`, `tests/oracle/` | Comparisons with the Go binary and its databases |
| `scripts/` | Build, test runner, layout check, and generators in `generate/` |
| `provider-sdk/` | Optional Go adapter for routes that are not native yet |

- No source files directly in `src/` or `src/internal/`, and no tests directly
  in `tests/`.
- Name files after what they do. Do not use milestone or ticket codes (`b8q`).
- Each directory is one namespace, named after its path: drop `internal/`,
  shorten `llm/providers/` to `providers/`, drop `responsesproviders/`, and turn
  `/` into `.`. So `src/internal/session/continuity` is `session.continuity` and
  `.../responsesproviders/zen` is `providers.zen`.
- Blood has no imports. Inside a namespace use bare names; outside it use the
  full path, as in `config.load(...)`. Only `pub` items are visible outside.
- Do not repeat the namespace in a name: `mcp.call`, not `mcp.mcp_call`.
- A local variable hides a namespace with the same first word. Use `cfg` or
  `tool_names`, not `config` or `tools`, where you also call that namespace.
- C has no namespaces, so prefix exported C names with the subject: `tool_`,
  `provider_`, `proxy_`, `opencode_`.
- C includes are relative to `src/`: `#include "internal/app/proxy/proxy.h"`.
- A new `.c` file goes in `c_sources` in `src/package.blood`, and a new foreign
  function in `symbols`.
- A new directory needs a row in `PACKAGES.md`.
- Blood unit tests go in the file they cover or in a `*_tests.blood` beside it.

Generated files are `internal/agents/builtin/data.blood`, `internal/serveui/assets.inc`,
`internal/codemode/prelude.h`, `internal/live/page.inc`,
`internal/sqliteutil/schema.inc`, `internal/tools/catalog.inc` and OpenCode Go's
`rules.blood`. Change the source and rerun the generator in `scripts/generate/`
(`tests/oracle/generate.py` for the schema) instead of editing them.

## Build and test

```sh
make                                # build ./term-llm, nothing else
make test                           # native Blood tests, then every CLI test
make test ARGS="tests/proxy"        # CLI tests for one area
make test ARGS="-k bedrock"         # CLI tests by file name
make layout                         # file placement, includes and doc paths
make verify                         # layout, then everything in make test
make frontend                       # build local frontend/ via Vite and embed assets
make update-web                     # mirror web UI from ../term-llm and build here
```

- Run the tests for the area you touched, plus `make layout`, before finishing.
- Many CLI tests need Linux or a Playwright browser, so a full run on macOS has
  failures that are not yours. Save results before and after your change with
  `make test ARGS="--json before.json"` and compare them.
- Tests use temporary homes and local fake servers. Never point one at a real
  account, home directory or database.
- Add a test that fails without your change. For anything that asks permission,
  also test that a denied action did not happen.

Setup, SDK rules and recovery steps are in [CONTRIBUTING.md](CONTRIBUTING.md).

## Commits

Use a short imperative subject, and keep file moves separate from behavior
changes. Do not commit unless asked.
