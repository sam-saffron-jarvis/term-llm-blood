# term-llm in Blood

Experimental port of [term-llm](https://github.com/term-llm/term-llm). The goal is to run the same workflows with the same configuration and approval decisions. This is a separate implementation, not an upstream release.

**Start with the [campaign ledger](CAMPAIGN.md)** for current status, acceptance tests and remaining gaps.

## Try a read-only worker

In an eligible interactive chat, ask the developer to read a file in `repo/` using `cwd: "repo"`. The terminal shows the directory and tools before you approve. Omitting `cwd` gives the worker no workspace. [Setup, examples and limits](B1.md).

## Try isolated builders

For a small, reviewable edit, add `build: true` to a scoped developer assignment. This opts into a **private copy**, not permission to modify your project. Review the returned diff and the test outcome separately. [Examples, limits and platform requirements](B2.md). For a local demonstration, run `python3 -B tests/b2_repository.py "$PWD/term-llm"` from a full Git clone on a supported Linux host. No model account is required for that test.

## Keep chatting while workers run

Choose `a` at the startup offer when advanced delegation is available. You can assign a model and effort to each worker, steer or cancel by handle, and request one parent response when results arrive. `y` keeps the earlier defaults. [Routes, approval and lifecycle](B3.md).

## Use an installed agent profile

Type `/profile on` before the first turn in a fresh `chat @name`. Review the listed tools. Custom scripts, memory writes, skill resources and session lookups require individual approval. Local scripts have your OS permissions. [Usage and limits](B4a.md).

## Run approved host tools and teams from Code Mode

In a fresh eligible `chat @name`, decline the legacy startup grant and type `/profile code` before your first message. Review the list of tools. Model cells can use `await tools.read_file(...)` or `await swarm.run(...)` when eligible. Writes, script calls and teams still require their own approval. [Usage and limits](B4b.md).

## Compact a working chat and resume it after restart

Start a fresh `chat --session-db ./history.db`, enable `/continuity on` before the first turn, and use `/compact` to trim older exchanges. Resume with the same database and `--resume`. A completed tool result can return as evidence, never as permission to run it again. [Usage and limits](B5a.md).

## Recover interrupted work and branch a chat

With continuity enabled, `/undo`, `/redo` and `/fork` change the conversation, not files on disk. On restart, check the recovery note before retrying an interrupted action. An unknown outcome means the action may already have happened. [Usage and limits](B5b.md).

## Approve a file read in the existing Web UI

The unchanged browser frontend can now use a named Blood agent. In a dedicated workspace, start bearer-authenticated `serve web --agent NAME --approval prompt --read-dir "$(pwd -P)"`. Read, glob and grep each require one-time consent. Plain web is still text-only. [Usage and limits](B6a.md).

## Attach UTF-8 text and PNG images

In the named web agent, use **Add → Upload file** for up to four UTF-8 `.txt` or PNG files, each at most 64 KiB. Uploaded bytes are temporary, not part of a durable conversation backup. The agent still needs separate approval to read the workspace. [Usage and limits](B6b.md).

## Delegate a read from the browser

A named web agent can delegate to an explicitly allowed installed worker. Approve its launch, watch its progress, and reload while it runs. A child file read needs a separate decision. The worker runs inside one parent response; it is not a detached session. [Usage and limits](B6c.md).

## Run an installed agent in the background

Use `serve jobs` and the ordinary v2 `jobs` client to schedule a named, read-only agent. An explicit workspace and tool policy are required. The server runs the job in a separate process; the client can follow the active run and its recorded tool events. [Usage and limits](B7a.md).

## Queue a detached worker and collect the result

A named Web agent can queue work and keep talking. After two one-time decisions, `queue_agent` returns a run ID before the worker finishes. Refresh the original conversation for an opted-in completion notice, then use `wait_for_jobs` with that ID for the stored result. [Usage and limits](B7b.md).

## Migrate historical sessions without running Go

`db migrate sessions SOURCE NEW-COPY` can upgrade historical offline Go session stores to v87 without the migration companion. Use a private copy, stop writers first, and leave the original untouched. This is not a live database upgrade. [Usage and limits](B8a.md).

## Migrate all three historical stores without the Go helper

The CLI can now make validated offline copies of supported proxy, session and jobs stores without a Go migration executable. Older origin-only proxy grants cannot be preserved safely and require new grants. [Usage and limits](B8b.md).

## Standalone CLI progress

These workflows run with the Blood CLI alone in isolated tests. The links describe the exact configurations, restrictions and remaining dependencies. A local protocol fixture does not certify a live service.

- **[Run direct Zen requests without the provider adapter](B8c.md)** — Stream answers, list non-free model IDs and complete approved tool calls on supported direct configurations.
- **[Resolve new OpenCode Go chat models on custom endpoints](B8d.md)** — Look up ordinary model IDs on an explicit direct base before starting Chat Completions.
- **[Route new Muse Spark and Gemini models](B8e.md)** — Use Responses or Gemini streaming for unpinned models on a direct OpenCode Go custom base.
- **[Route delegated OpenCode models by their live catalog](B8f.md)** — Stream Chat Completions, Responses, Messages or Gemini using the authorized proxy route and separate public metadata.
- **[Honor advertised OpenCode effort and token budgets](B8g.md)** — Resolve exact model IDs first, then apply advertised effort levels to supported delegated routes.
- **[Stream Grok Responses through a scoped proxy](B8h.md)** — Use an eligible plain Grok model through a v2 proxy, including approved tool calls and multi-turn Web Responses.
- **[Select Copilot protocols from the scoped catalog](B8i.md)** — Route delegated models to Chat Completions or Responses using the advertised endpoint.
- **[Accept existing OpenCode Go YAML options](B8j.md)** — Use scalar model lists, scoped proxy tags and eligible HTTPS file references on supported delegated paths.
- **[Use named direct Zen and OpenCode Go profiles](B8k.md)** — Keep the selected YAML key distinct from the provider type for inference and live model listings.
- **[Select named OpenCode Go profiles through a proxy](B8l.md)** — Match the selected YAML name to the advertised proxy route for eligible unpinned models.
- **[Resolve delegated Grok reasoning levels](B8m.md)** — Apply catalog effort settings and output caps while keeping ordinary model requests on their previous route.
- **[Use tagged Grok and Copilot routes](B8n.md)** — Keep a proxy tag on the same authorized binding from discovery through tool follow-up.
- **[Bind named Grok and Copilot profiles by their selected key](B8o.md)** — Use the profile name for discovery and authorization and its type for wire format.
- **[Run delegated Bedrock OpenAI Responses natively](B8p.md)** — Keep full Bedrock model IDs and reasoning settings through approved tool calls.
- **[Stream delegated Bedrock Anthropic Messages natively](B8q.md)** — Decode AWS EventStream and SSE on the selected Bedrock proxy route.
- **[List live models for named delegated OpenCode Go profiles](B8r.md)** — Fetch the selected profile’s model list without a warm inference cache.
- **[Route pinned OpenCode models through named delegated profiles](B8s.md)** — Use the selected profile for Chat, Responses, Messages and Gemini inference.
- **[Use named delegated OpenAI Responses profiles](B8t.md)** — Keep the selected OpenAI profile across discovery, listing and approved tool calls.
- **[Run named delegated Zen Chat Completions natively](B8u.md)** — Use the selected Zen profile for scoped listings and tagged or untagged Chat Completions.

## Where to look

- `src/` — Blood application and C host bindings. Start with `entry.blood`, `chat_session.blood`, `code_turn.blood` and `swarm_turn.blood`.
- `tests/` — executable-level tests, including isolated home directories, local provider fixtures and real PTY drivers.
- `provider-sdk/` — optional Go provider adapter, still needed for some transports. `compat22/` contains historical database fixtures and the reference implementation for differential tests, not a runtime dependency.
- [S52 reference](S52.md) — historical manual from the binary distribution. Its bundled binaries, demo assets and private lab paths are not part of this source repository.

## Build

This checkout targets [Blood 0.0.28](https://github.com/anomalyco/blood/releases/tag/v0.0.28) on Linux x86-64. Use the version specified for your checkout: the package format changes across SDK releases. Install the system development libraries for OpenSSL, libevent, Jansson, libseccomp, libcurl, libyaml, libpng, giflib and SQLite.

```sh
export BLOOD=/absolute/path/to/blood
(cd src && "$BLOOD" pkg fetch && "$BLOOD" pkg fetch --frozen)
./build.sh
./term-llm --help
python3 -B tests/test_s52_journey.py "$PWD/term-llm"
```

On a fresh machine the first fetch verifies the locked dependencies and creates local provenance receipts. Starting with `--frozen` alone fails until those receipts exist. The main build checks the package, runs native tests and compiles an optimized executable. Run it locally from the checkout, alongside rather than over your existing CLI. The Python tests need Python 3 and some also need PTY, image or network-fixture dependencies. The external historical baseline suite is not required for the build.

The optional provider adapter and test-only migration oracle target the upstream Go tree at `721c9686607bf9bb97703061be88c7a424c90db4`. With a clean checkout of that revision and Go modules already cached:

```sh
./build-provider-sdk.sh "$GO_CHECKOUT"
# Optional test oracle only. Keep it out of the runtime directory.
python3 compat22/build.py "$GO_CHECKOUT" /absolute/path/to/private-test-bin/term-llm-db-migrate
```

MIT. See [LICENSE](LICENSE), [third-party notices](licenses/) and the licenses accompanying vendored source.
