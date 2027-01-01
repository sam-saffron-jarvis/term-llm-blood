# Porting campaign

Work proceeds in order. A stage is complete only when the executable demonstrates the behavior. A narrower slice is recorded as such. Commits are the implementation history; this page is the current handoff.

| Stage | User-visible exit test | State |
| --- | --- | --- |
| S52 · starting point | After opt-in, launch a single tool-less worker and a board-only team from native chat | Previously verified on 0.0.25 |
| B0 · toolchain | Rebuild on Blood 0.0.28, preserve the inherited test suite | Verified |
| B1 · readers | A child and a team can find and read real files under an approved root, without write access | [Verified](B1.md) |
| B2 · builders | Isolated workers can edit and test with approval, returning verified patches without changing the parent tree | [Verified, constrained tests](B2.md) |
| B3 · orchestration | Route individual members, steer a running job, receive completion asynchronously and recover interrupted work | [Verified in-session](B3.md) |
| B4 · agent compatibility | Run ordinary profiles, skills, custom tools, memory writes, session search and Code Mode including swarm.run | [Profiles](B4a.md) and [Code Mode](B4b.md) verified for documented tools |
| B5 · continuity | Compact, restart and resume a tool-using session without duplicating actions or losing context | [Compaction](B5a.md) and [interruption recovery and branching](B5b.md) verified for opted-in native chat |
| B6 · web | Existing frontend talks to Blood with tool decisions, uploads, reattachment and child activity | [Approvals](B6a.md), [uploads](B6b.md) and [live child activity](B6c.md) verified in the existing frontend |
| B7 · automation | Execute agent jobs, background work and notifications with accurate lifecycle and delivery outcomes | [Background agent jobs](B7a.md) and [original-chat completion notices](B7b.md) verified; no external delivery |
| B8 · independence | Exercise the supported workflows from an extracted package with neither Go nor Go helpers available | [Database migrations](B8b.md) and [provider progress](B8u.md) verified within documented scope; SDK still required |

## Acceptance

- Sol Medium workers collaborate on a shared board. Astra High owns integration. Review is independent of implementation.
- Keep the upstream configuration format and explicit approval and model restrictions. No new port-only YAML keys.
- For a parity claim run the same executable-level journey on Go, the prior Blood release and the candidate. Record what differs; a mock or a nearby command is not evidence of parity.
- Run native tests and CLI regressions, check the extracted package, rehearse rollback and smoke-test any installed CLI. Keep generated binaries, user configuration and test transcripts out of Git.

## B0 · SDK upgrade

The Linux x86-64 SDK archive for 0.0.28 matched the release SHA-256 `6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b`. The manifest now supplies an explicit source for three existing grants without adding capabilities. Five locked packages point at `anomalyco/blood` revision `c3b7430d145ebedb7248e0b92a86780d14c8c211`. The CLI and ACP client report 0.0.28.

The optimized build passed 1,244 native tests, 961 executable scripts and the configuration, exec, ask and historical Go controls. One preceding run timed out at `/quit` in `test_n04_chat_skill.py`. The same executable passed that script three times in isolation and passed the full rerun. No test was changed. The cause of that intermittent timeout is not established.

A clean GitHub clone without the two Go helpers also passed the native suite and S52 PTY journey. Fetching dependencies before the frozen check populated the empty cache without modifying the lockfile. The extracted package and installed CLI passed both S52 scripts. Rollback to S52 was exercised, including a real automatic rollback when the smoke harness set an incorrect launcher home.

## B1 · approved workspace readers

Single workers and concurrent team members can read an approved existing project subdirectory in interactive chat. [Examples and restrictions](B1.md). The parent and worker must both allow each tool. Dropped cancellation signals, incomplete searches over large files and worker refusals accompanying tool calls are covered by regression tests.

The [paired PTY test](tests/b1_parity.py) asks the built-in developer to read a fresh random value from `repo/beacon.txt`, with a decoy in the parent directory. The Go reference (v0.9.170) and B1 both returned the value in a completed child receipt and displayed the answer (four Responses requests). B0 rejected the same `cwd` before launching the worker (two requests). The test uses a local provider. The provider selector is the same; Go sends it literally and Blood splits off effort. Approval UI and supported tool sets differ. This proves relative workspace reads, not equivalent confinement or full team parity.

Run `python3 -B tests/b1_parity.py /absolute/path/to/binary MODE` with `go`, `b0` or `b1` for the corresponding expected outcome. `tests/test_b1_journey.py` separately checks continuation and concurrent team reads with the board. Final checks: 1,253 native tests, 964 CLI scripts, Go controls and independent re-review passed.

## B2 · isolated builders

The [repository exercise](tests/b2_repository.py) unpacks the entire B1 commit and adds a small checker (1,979 files total). Two concurrent developers read the same line in `src/b1_profile.blood`, coordinate through the board, edit the error message differently, and run the approved Python check in separate working copies. Both patches passed `git apply --check` and reproduced the expected bytes when applied independently. The original tree was unchanged. The provider is scripted on loopback; the terminal, workers, file operations, checks, and patch application are real. This is not a self-hosted compiler build.

The [paired journey](tests/b2_parity.py) uses the same underlying read, edit and test assignment. Go edits a disposable copy directly, with separate shell approval. B1 rejects the build arguments; B2 returns a verified diff from a private copy. The new modes are deliberately narrower than Go: one or two foreground developers, bounded text changes and an optional exact `python3 path.py` test under Linux Landlock and seccomp. No arbitrary shell and no automatic patch application. [Details](B2.md).

Final verification: 1,263 native tests, 966 executable scripts, the Go controls and independent re-review passed. Coverage includes the 32 MiB / 4,096-entry source boundary, escaped edits, switching saved sessions and cancellation.

## B3 · routed background work

The [positive route comparison](tests/b3_route_comparison.py) uses a Sol Medium parent and requests an Astra High developer in an approved subdirectory. Both Go and B3 sent the child request with the correct model and effort and returned a fresh file value, not the decoy in the parent directory. B2 rejected the new arguments. Go waited by default, whereas B3 returned a handle and the parent explicitly collected it.

The [separate team journey](tests/b3_parity.py) uses the port’s `swarm_run` API. Two differently routed workers remain busy while the parent answers another question. Both file results arrive in one idle wake. Go does not expose this exact tool, and B2 rejects the new arguments; neither is a positive team-parity control. Both experiments use a synthetic loopback provider with real PTYs and worker processes.

[Advanced delegation](B3.md) is opt-in. Interrupted work is not silently repeated. Cross-process resumption belongs to B5; builders remain foreground-only. The earlier interrupted snapshot on `wip/b3-orchestration` is superseded by the integrated work on `main`.

Final verification: 1,281 native tests and 972 executable scripts, Go controls and independent re-review. Coverage includes a delayed paste during a wake, generation handoff, all eight 8 KiB team outputs and switching saved sessions with work active.

## B4a · Use an installed agent profile

[The profile comparison](tests/b4a_parity.py) runs the same Go agent YAML and Python JSON script on three executables against a loopback provider. Go and B4a returned matching JSON and each ran the script once. B3 did not advertise or run it. B4a adds an exact script approval beyond Go’s workspace consent. No implicit consent or restored grants.

The session test now starts a real profile chat, saves it, exits and finds it in a fresh chat. It excludes foreign and unowned records. The stale-hash memory test checks both the unchanged fragment and a failed terminal status. One earlier suite run saw the historical web fixture exit before readiness; three unchanged isolated runs and the full rerun passed. No cause was established.

Final verification: 1,290 native tests, 980 executable scripts, Go controls and independent re-review passed.

## B4b · Run approved host tools and teams from Code Mode

[The JavaScript comparison](tests/b4b_parity.py) uses the same installed profile and cell across Go, B4a and B4b. The cell discovered a custom schema, read a fresh value and passed it to a real Python tool. Go and B4b succeeded with different consent flows. B4a offered the direct tools but not the bridge. The profile can use Go’s `spawn_script` lifecycle shorthand; an explicit denial of a required control still wins.

[The concurrent team test](tests/test_b4b_teams.py) requires two workers to exchange fresh data through the native board. The pending-cell test verifies no replay after cancelling an approved team wait. The local provider is scripted; QuickJS, the tools and workers are real. This does not add arbitrary shell access or memory fragment tools to JavaScript.

Final verification: 1,296 native tests, 985 executable scripts, Go controls and independent re-review passed.

## B5a · Compact a working chat and resume it after restart

The executable journey made a real read and an approved write, compacted and resumed on the same installed profile without repeating the write. Go and B5a both preserved the original goal and the paired evidence; B4b had no compaction and resumed with dialogue only. In a separate B5a test with 16 older exchanges, the actual outbound request fell from 21,170 to 5,480 bytes, then 5,298 after restart. That is one fixture, not a speed or token benchmark. Repeated compaction also preserved a selected reply when the only relevant keyword lay beyond byte 1,000 of the original question.

This is opt-in, local and deliberately lossy. It keeps eligible read/write pairs and a bounded working context in a private companion beside the explicit database. It does not yet account for effects interrupted before a turn finishes. See [B5a](B5a.md) for the storage and provider limits.

Final verification: 1,308 native tests, 990 executable scripts, Go controls and independent re-review passed.

## B5b · Recover interrupted work and branch a chat

The crash test interrupted the CLI after an approved edit reached disk but before the provider finished. On a first turn and after an earlier checkpoint, the edit happened once. A second restart after an unrelated successful turn still identified the edit as missing its final exchange. Forcing the receipt save to fail left the outcome unknown rather than replaying the edit. A separate two-worker test recovered the interrupted team and pending steering without recreating a process or a permission.

Go and B5b both excluded a write pair from the next request after undo, restored it after redo and retained the earlier read. B5a did not recognize the commands. A fork kept the source conversation intact. This is bounded historical evidence, not restoration of running processes, and undo cannot cross a compacted boundary. See [B5b](B5b.md).

Final verification: 1,311 native tests, 998 executable scripts, Go controls and independent re-review passed.

## B6a · Approve a file read in the existing Web UI

Real Chromium kept the same pending decision across a reload. Allow once opened the requested file exactly once, the streamed follow-up carried the evidence and the answer displayed its fresh value. A later prompt in the same session used that history without repeating the read. Denial did not open the target. Authenticated cancellation also worked, but while the decision is open the existing browser modal blocks Stop; Deny rejects the tool and continues the response.

The HTTP comparison used the same repository task with an interrupted stream. Go approved workspace access for the session, B6a approved a single call, and B5b rejected the named-agent web request while its plain text control worked. This is an opt-in, loopback, read-only workflow. See [B6a](B6a.md) for exact prerequisites and limits.

Final verification: 1,323 native tests, 1,001 executable scripts, Go controls and independent re-review passed.

## B6b · Attach UTF-8 text and PNG images

Go and Blood delivered the same document and image to a local provider in one user turn. The fixture checked all 133 UTF-8 bytes and the original 306-byte PNG and its pixels. Go added a path hint; Blood used ordered parts without it. B6a rejected uploads but its ordinary named chat worked. Chromium verified file selection, rendered attachments after reload, and a single separately approved workspace read.

A rejected oversized turn now leaves its uploads usable: removing one file and retrying sent the three remaining original references without uploading again. After admission the references are single-use. Bytes expire after an hour or server shutdown. Metadata can outlast them; in that case the server refuses to silently continue without the files. See [B6b](B6b.md) for the limits.

Final verification: 1,329 native tests, 1,005 executable scripts, Go controls and independent re-review passed.

## B6c · Delegate a read from the browser

In real Chromium the parent read the first file, launched a named worker on its own model, reattached while that worker was running and approved the second read. The fresh value reached the matching parent call, appeared once in the expanded child card and survived a later prompt without another launch or read. Denial, Stop, timeout, and a missing worker were exercised separately.

The same browser task worked on pinned Go under a session workspace grant. B6b completed the parent read but did not launch the worker. B6c used three one-time decisions: parent read, launch and child read. This proves the user journey, not identical permission or lifecycle semantics. The existing frontend assets are unchanged. See [B6c](B6c.md) for the exact one-level, one-worker limits.

Final verification: 1,342 native tests, 1,008 executable scripts, Go controls and independent re-review passed.

## B7a · Run an installed agent in the background

Pinned Go and Blood both executed the same definition and used the real workspace value in the answer. The earlier B6c build rejected the definition before inference. Four separate runs, including a once trigger and a manual cron run, made four reads and eight provider requests. The once job disabled itself, and triggering the cron job manually did not move its next occurrence. Restart did not replay interrupted work.

A completed refusal is a failed job but still a measured turn. The fixture recorded 23 input and 9 output tokens for one such reply without returning the text. A cancelled or truncated second reply did not count as complete. This first path is local, single-worker, explicitly read-only, and does not create a persistent agent session. See [B7a](B7a.md).

Final verification: 1,348 native tests, 1,013 executable scripts, Go controls and independent re-review passed.

## B7b · Queue a detached worker and collect the result

Chromium completed another parent turn while a real background worker was held. On release, exactly one scoped file read yielded a fresh value and one notice appeared on refresh. The originating conversation could collect the result after restart. Another conversation could not. An interrupted job became `worker_lost` without replay. With notifications off the result remained available but no card appeared.

Pinned Go ran the detached task and an automatic notice turn. B7a had scheduled jobs but no web queue tool. B7b requires separate decisions for launching and for the workspace read scope. Its durable notice is visible on refresh or reopen; it does not initiate inference, live push, or an external message. See [B7b](B7b.md) for the exact policy and lifecycle.

Final verification: 1,356 native tests, 1,017 executable scripts, Go controls and independent review passed.

## B8a · Migrate historical sessions without running Go

The unchanged historical suite used the same 108 synthetic inputs with only the CLI in its directory. B7b passed 6; B8a passed 92. The change is entirely in sessions: from 2 of 88 to 88 of 88. Jobs remained at 3 of 3 and proxy at 1 of 17. The full package with the proxy migrator still passed all 108.

The session chain is one evolving fixture, not 88 independent real databases. We also compared schema, typed data and full-text search against copies upgraded by the pinned Go migration executable, tested seven populated variants and rejected future versions without publishing a destination. [B8a](B8a.md) documents limits, checks and reproduction.

Final verification: 1,356 native tests, 1,021 executable scripts, Go controls and independent review passed.

## B8b · Migrate all three historical stores without the Go helper

With only the candidate executable present, 88 session, 17 proxy and 3 job inputs matched the logical schema and data of the pinned Go upgrades: **108/108**, up from **92/108** on B8a. The database companion is no longer shipped. Three representative upgrades were traced and launched no second executable. The v1 and populated v7 proxy cases succeeded with the Go migration tool and the new CLI, while B8a without its sibling refused both.

Review found that an unrelated high-precision JSON decimal could round during the v9 rewrite. Targeted edits now preserve it. Both populated decimal cases matched Go, and an out-of-range number was refused without publishing a copy. These are synthetic offline migrations, not an in-place or live-store upgrade. The provider SDK is still required for some routes.

Final verification: 1,356 native tests, 1,027 executable scripts, Go controls and independent review passed.

## B8c · Run direct Zen requests without the provider adapter

A copied CLI used the same custom loopback base, model and configuration as the pinned Go binary. Both sent two authorized inference requests (including an alias) and one catalog request; B8b without the provider adapter failed before HTTP. The catalog comparison is about IDs, not pricing.

Testing the shared route caught a second-turn Web Responses failure. The direct Zen route now keeps its validated startup configuration between turns while checking each selected model. The controls also cover a Guardian denial, a paired read result, print-only exec and edit preview, decline and approval. Other credential modes and transports still use the SDK.

Final verification: 1,358 native tests, 1,033 executable scripts, Go controls and independent review passed.

## B8d · Resolve new OpenCode Go chat models on custom endpoints

Pinned Go and the isolated Blood CLI both sent `GET /v1/models` and then `POST /v1/chat/completions` for an unpinned selector and a mixed-case literal ID ending in `-Max`. The B8c executable alone made no requests. The selector and any normalized wire ID remain subject to model policy. Invalid discovery stops before inference; unlike Go, this route does not infer on catalog failure.

A tool follow-up reuses its resolved binding. Web Responses keep startup configuration but reset transfer state at each turn. Direct unpinned Gemini, Muse Spark and four delegated protocol probes still needed the SDK at this checkpoint.

Final verification: 1,362 native tests, 1,038 executable scripts, Go controls and independent review passed.

## B8e · Route new Muse Spark and Gemini models

On the same isolated custom base, Go and the new CLI issued a model lookup followed by the correct protocol-specific requests. Muse Spark completed two Responses submissions around a real approved file read; Gemini streamed an answer using its model-specific endpoint. B8d without the SDK stopped before I/O in both cases.

The standalone controls exercised signed Gemini tool replies, edit approval, Web turns and cancellation without a retry. The three direct families now pass; four delegated examples still required the provider adapter at this checkpoint.

Final verification: 1,364 native tests, 1,042 executable scripts, Go controls and independent review passed.

## B8f · Route delegated OpenCode models by their live catalog

Go and the standalone CLI completed eight delegated cases, including all four protocols under the same new model ID. B8e alone made no HTTP requests in those cases. Separate loopback origins verified that the public catalog supplies metadata only. A fresh randomized ID also completed an approved file-read round trip on each protocol.

Four historical tests exposed discovery traffic on near-misses of pinned IDs. Unrecognized variants in those 21 families now stay on the previous SDK path before native I/O. All 42 boundary cases and a distinct-family positive control passed. The original three direct and four delegated plain probes now all complete. Effort suffixes for new delegated IDs still require the SDK here.

Final verification: 1,369 native tests, 1,045 executable scripts, Go controls and independent review passed.

## B8g · Honor advertised OpenCode effort and token budgets

All four unpinned `-high` requests failed before HTTP on standalone B8f and completed on Go and B8g. With the same synthetic limits, the wire fields matched: `reasoning_effort` on Chat, `reasoning.effort` on Responses and a 1,500-token thinking budget on Messages and Gemini. Advertised `max` used 3,000 tokens in the budget cases. Literal IDs still win.

For unadvertised suffixes Go can guess Chat Completions. This implementation refuses that route change. Tests checked both selector and base permissions, 84 reserved-family controls, four tool continuations and Web startup policy.

Final verification: 1,380 native tests, 1,048 executable scripts, Go controls and independent review passed.

## B8h · Stream Grok Responses through a scoped proxy

Pinned Go and standalone Blood discovered the Grok profile, used the dynamically advertised mount and streamed the final answer. B8g without its SDK stopped before HTTP. The positive comparison also exercised an approved file read, its exact paired result, opaque reasoning data and the 64,000-token output clamp.

The follow-up stays on its original binding. Fresh turns rediscover the route. Failed or incomplete streams do not dispatch new tools or retry through a different transport. Direct login, effort selection and unported options still need the adapter at this checkpoint.

Final verification: 1,382 native tests, 1,051 executable scripts, Go controls and independent review passed.

## B8i · Select Copilot protocols from the scoped catalog

Pinned Go and the standalone CLI streamed answers and completed a real file-read follow-up on both protocols. B8h without the SDK stopped before HTTP. The same unfamiliar ID switched protocols when its scoped catalog entry changed. Go required explicit workspace consent in the read fixture.

The checks covered incomplete streams, approvals, preview and decline, Web policy and no fallback after failed inference. Direct Copilot login remains outside this native path.

Final verification: 1,390 native tests, 1,056 executable scripts, Go controls and independent review passed.

## B8j · Accept existing OpenCode Go YAML options

The local comparison verified 12 native streams, including two HTTPS file-reference cases. Plain HTTP file references remain ineligible even on loopback. The 52-case TLS and configuration matrix included rejection of malformed input and an untrusted certificate before discovery. No new configuration keys or account access were introduced.

Final verification: 1,390 native tests, 1,060 executable scripts, Go controls and independent review passed.

## B8k · Use named direct Zen and OpenCode Go profiles

Pinned Go and the new standalone binary passed eight streamed requests and four live listings. B8j failed all twelve before HTTP. Separate profiles were checked with different endpoints, headers and model restrictions. The tool, Web, print-only exec and interactive approval fixtures also passed. Delegated aliases were outside this checkpoint.

Final verification: 1,396 native tests, 1,063 executable scripts, Go controls and independent review passed.

## B8l · Select named OpenCode Go profiles through a proxy

Go and the standalone candidate completed plain Chat Completions and high-effort Responses on distinct profile names and mounts. B8k needed the SDK before HTTP. The controls checked provider and model ceilings, approvals and startup bindings. Named live listing and pinned families still required the SDK at this checkpoint.

Final verification: 1,398 native tests, 1,068 executable scripts, Go controls and independent review passed.

## B8m · Resolve delegated Grok reasoning levels

Go and standalone Blood sent the resolved model and reasoning settings through the authorized Responses mount. The previous standalone build could not submit the effort requests. Tests checked literal ID precedence, approval of both the selected and resolved model, per-turn policy and tool continuation.

Final verification: 1,405 native tests, 1,072 executable scripts, Go controls and independent review passed.

## B8n · Use tagged Grok and Copilot routes

All three tagged requests passed on Go and standalone Blood. The B8m executable without the SDK failed before HTTP in all three cases. The tests also covered ordinary untagged calls, ambiguous labels, approval decisions and model restrictions.

Final verification: 1,405 native tests, 1,076 executable scripts, Go controls and independent review passed.

## B8o · Bind named Grok and Copilot profiles by their selected key

Six tagged and untagged journeys with file-read continuations passed on Go and standalone Blood; B8n needed the SDK for all six. Loopback fixtures covered both Copilot endpoints and Grok Responses.

Final verification: 1,407 native tests, 1,081 executable scripts, Go controls and independent review passed.

## B8p · Run delegated Bedrock OpenAI Responses natively

Seven differential cases exercised the Bedrock OpenAI route on loopback. The discovered proxy handles upstream authentication. Direct AWS access and other Bedrock protocols still required the SDK at this checkpoint.

Final verification: 1,412 native tests, 1,084 executable scripts, Go controls and independent review passed.

## B8q · Stream delegated Bedrock Anthropic Messages natively

Both stream formats passed on Go and standalone Blood where B8p required the SDK. Review caught a difference on blank SSE records; five variants now match Go, and malformed payloads still fail without replay.

Final verification: 1,417 native tests, 1,088 executable scripts, Go controls and independent review passed.

## B8r · List live models for named delegated OpenCode Go profiles

Five cold listing cases passed on Go and standalone Blood against zero on B8q. Invalid optional metadata no longer blocks discovery. The direct SDK refresh path retains B8q behavior.

Final verification: 1,420 native tests, 1,091 executable scripts, Go controls and independent review passed.

## B8s · Route pinned OpenCode models through named delegated profiles

Four named inference journeys now match Go without the SDK. A separate loopback sweep exercised 231 selectors across 57 IDs. The supported pins preserve literal precedence, model restrictions and approved tool follow-ups.

Final verification: 1,422 native tests, 1,095 executable scripts, Go controls and independent review passed.

## B8t · Use named delegated OpenAI Responses profiles

Tagged and untagged loopback requests matched Go without the SDK. Tests checked adjacent OpenAI mounts, catalog restrictions and stateless tool follow-up. WebSocket and mapped model configurations remain outside this native path.

Final verification: 1,426 native tests, 1,099 executable scripts, Go controls and independent review passed.

## B8u · Run named delegated Zen Chat Completions natively

The two named Zen requests now match Go without the SDK, joining the two named OpenAI cases from B8t. Loopback tests verified model restrictions and approved tool continuation. Other configurations still require the provider SDK.

Final verification: 1,430 native tests, 1,103 executable scripts, Go controls and independent review passed.
