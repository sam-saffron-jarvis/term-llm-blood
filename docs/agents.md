# Agents and tools

Start with [the CLI guide](cli.md) for configuration and chat basics. This guide
covers terminal agents; see [serving and automation](automation.md) for browser
agents and scheduled or detached workers.

[Approvals](#control-what-tools-can-do) · [Delegation](#delegate-a-task) · [Isolated builders](#request-an-isolated-edit-and-review-the-patch) · [Direct edits](#review-direct-file-edits) · [Code Mode](#run-a-javascript-cell) · [Skills and memory](#use-skills-and-memory-deliberately) · [Continuity](#resume-a-working-conversation-safely)

## Choose a profile and grant tools

```sh
./term-llm agents --builtin
./term-llm agents show reviewer
./term-llm chat @reviewer --tools none
./term-llm ask @reviewer --tools none 'Review this proposed change'
```

For an installed profile, put `agent.yaml` and optional `system.md` in
`${XDG_CONFIG_HOME:-$HOME/.config}/term-llm/agents/NAME/`. The folder is the
selector; YAML `name` is display metadata. A minimal manifest is
`description: Review proposed changes`. The binary embeds 19 Go profiles from
`721c9686`; the registry also checks absolute `agents.search_paths` in order.
User and search-path definitions take precedence over embedded roles; use
`agents.use_builtin: false` to disable the latter.
A project bundle is never selected implicitly; use `--agent ./path/to/bundle`.
`agents.preferences` and model allowlists apply even with an explicit route.

Built-in roles in interactive chat enable their declared subset of basic local
tools by default. Otherwise choose tools explicitly with `--tools LIST`, or in
a fresh `chat @NAME` for a trusted installed profile, decline any startup offer
and type `/profile on` before the first turn. Review the listed tools and press
`y` to grant them for this conversation. `/profile status` checks the grant;
`/profile off` revokes it. An alternate registry, explicit bundle path or
built-in role does not qualify. The grant does not augment `--tools`, bypass
profile or preference denials, or carry over to a new conversation, history
switch, route change or restart. Cold resume never restores previous consent;
an eligible named owner can request `/profile on` before the first new prompt.
Unsupported active Go settings can make a profile ineligible. Hooks, automatic
shell rules and repository fact collection are not enabled by embedding a profile.

With an eligible installed profile, `/profile on` can offer local tools,
selected skills, declared JSON scripts and profile-scoped history. An explicit
`spawn_agent` declaration can offer worker tools without a memory script; the
worker route, ceilings and separate approvals still apply. To expose
`session_search` and `session_read`, enable session history in the profile and
pass an eligible **absolute** `--session-db` path. Each call needs approval
and returns only bounded excerpts for that profile. New databases for named
installed chats use the Go-compatible schema and record the trusted registry
key. Old unowned sessions are not relabeled; private v1/v2 stores are not
converted or made searchable. See [session storage](storage.md).

Custom tools use the existing `tools.custom` declaration with `call: json` and
supported input schema keywords. Each call shows the validated arguments,
bundle-relative Python entry point and SHA-256 of the pinned script sources,
including eligible siblings. Input is JSON on stdin, not shell interpolation;
execution is bounded to 60 seconds and 64 KiB of script output. **The sanitized
environment is not a sandbox:** these scripts run with your OS permissions.
Do not approve untrusted code or disclose material you cannot send to the model.

## Control what tools can do

- `--tools none` disables local tools. A comma-separated list can select just
  `glob,grep,read_file`; the current directory is the default root and ordinary
  reads can reach the model without another prompt. `manage_workspace` lists,
  grants and revokes additional roots for the live session; changing roots
  requires interactive approval. `grep` uses `/usr/bin/rg`.
- `--tools all` (or quoted `'*'`) selects the standalone Go set documented in
  `ask --help`; optional `spawn_script` and `inspect_media` require explicit
  selection. MCP has its own selection and approval rules. `view_image` sends
  image bytes, `show_media` previews local PNG or UTF-8 text, and `inspect_media`
  uses `/usr/bin/ffmpeg` and `/usr/bin/ffprobe` for metadata and bounded video
  samples, not audio replay. Tool attachments total at most 1 MiB, subject to
  a lower provider request limit. `image_generate` uses this binary's delegated
  image command, with at most one input and a new output in the workspace.
- `write_file` and `edit_file` do scoped writes and unique replacements.
  `unified_diff` supports multiple hunks on one existing file, not fuzzy
  matches, creation, deletion or multi-file patches. Shell uses `/bin/sh -c`
  with a minimal environment and bounded capture. Its starting directory is
  scoped, but the command is **not sandboxed**. `ask_user` prompts at the terminal.
- `initiate_handover` changes subsequent system instructions and
  `run_agent_script` runs an approved installed script. Both use the trusted
  installed agent directory, not project paths or the full Go agent runtime.

Fresh `ask` and `chat` default to Guardian auto review for `shell`,
`write_file` and `edit_file`. Use `--approval prompt` for manual decisions or
`--auto` for explicit Guardian review. Precedence is the CLI, then
`ask.approval_mode` or `chat.approval_mode`, then `approval.default_mode`, then
auto. Cold resume defaults to prompt unless explicitly overridden; switching
saved chats returns to prompt. In idle chat, Shift+Tab toggles the mode. Esc
cancels active review; changing mode cannot approve a pending manual prompt.

**Guardian sends the proposed action, paths, write contents and bounded
conversation evidence to the configured reviewer, even if your main model is
local.** The reviewer has no tools and treats only authored user text (not
files or piped input) as user evidence. Pin it with `guardian.provider` and
`guardian.model`; otherwise it starts with the configured default provider
and prefers its fast route, not the foreground `-p` override. It uses the Go
default policy or a regular file at `guardian.policy_path` (relative to the
current directory or absolute). `guardian.timeout_seconds` defaults to 90.
Failed setup falls back to manual approval only on a terminal; malformed,
oversized, denied or timed-out decisions never authorize an action. A positive
review still leaves ordinary tool restrictions in force.

Guardian is not a blanket grant: it reviews each eligible call; scripts, MCP
calls, diffs, handovers, image generation, workspace changes and worker
launches still need their own interactive decisions. No unattended `yolo`,
persistent pattern grants or reviewer routing fallback. Review the complete
arguments and trusted scope; if the terminal cannot show them, approval fails
closed. Use Ctrl+O for Inspector and Ctrl+E for expanded details.

## Delegate a task

**Explicit tools.** `chat --tools spawn_agent,read_file` can offer an installed
child a pinned directory if its trusted profile explicitly enables `read_file`.
Use an existing proper subdirectory for `cwd`, not the workspace root. The
child uses the parent's provider and model and cannot inherit extra roots.
Without an approved scope it has no tools, even with `--tools all`. Adding
`spawn_agent` includes `wait_agent`, `list_agents`, `continue_agent` and
`cancel_agent`. A wait expiring does not cancel a child. A continuation needs
fresh approval and keeps the approved scope.

**Interactive workspace workers and teams.** For the startup offer in fresh
`chat @NAME`, use an eligible installed parent on the delegated ChatGPT route,
without `--tools`. Eligibility requires a supported `memory_recall` or
`memory_inspect` declaration, explicit `spawn_agent` and `spawn_script` under
`tools.enabled`, and `spawn.max_parallel` (1–32) and `spawn.max_swarm_parallel`
(at least 2). Press `y` to grant the displayed tools; Enter or Esc declines.
The `spawn_script` declaration here does not grant Code Mode. In this mode,
foreground workers use the parent's pinned route. For example, ask for these
`spawn_agent` arguments:

```json
{"agent_name":"developer","prompt":"Summarize the configuration layout without modifying it.","cwd":"repo"}
```

For `swarm_run`, put `cwd` once at the top level next to `agents`, an array of
`{"agent":"developer","prompt":"..."}` assignments. Teams have two to eight
members subject to the profile ceiling; they share a temporary board via
`board_read` and `board_post`. Only one team can be active and it cannot run
alongside individual workers. Omitting `cwd` gives no tools to a solo worker
and only the board to a team. When scoped, every worker needs at least one
approved reader: the effective intersection of the session grant and both
profiles (including preferences), limited to `read_file`, `glob` and `grep`. No
absolute paths, traversal, links or hidden components, including `.git`.
The scope pins directory identity, not file contents. Scoped grep skips files
over 256 KiB and reports an incomplete search. Approve each launch or
continuation separately; a continuation cannot expand workspace or tools.
Worker prompts, results and board posts can go to the selected provider. There
are at most four model requests per team member, including board continuations. A solo
foreground worker has a 120-second deadline; the initial launch waits at most
30 seconds. Collect unfinished work with `wait_agent`.

**Live background work.** When offered, choose `a` instead of `y` at startup.
Add `background: true` and an exact `model: "chatgpt:MODEL-WITH-EFFORT"` pin to
a solo launch, or a pin on each assignment in a background team. Use a concrete
supported pin on the parent's delegated provider. Case-sensitive provider
allowlists can admit supported efforts with a base ID; embedded role allowlists
need an exact `chatgpt:` selector or `chatgpt:*`. Profile defaults are not grants;
custom ChatGPT catalogs do not qualify and rejected pins never silently reroute.
Background work may have approved read-only scope, not builder tools. Approve
the exact routes, scope and optional `wake: true` (which can start a parent
provider response). Otherwise completion displays a notice without a new
response; it does not touch your draft.

Copy the `handle` and `generation` from the launch receipt. Use both with
`wait_agent` (0–30 seconds, 0 by default) or `cancel_agent`; `cancelling` is not
terminal. `continue_agent` queues one steering prompt for the next safe boundary;
for a team supply the target `member` from the receipt. A queued prompt is not
proof of delivery. Collect a finished solo result before requesting a fresh,
separately approved generation on the same scope and route. Finished teams
cannot be continued. Clear, history switch or exit stops live work; it is not
restored on resume. An interrupted receipt is not success or permission to retry.

**Standalone teams.** `swarm @developer --count 3 --concurrency 3 --json 'Review this design'`
uses the configured delegated ChatGPT route and a temporary board. Set
`--swarm-tools=none` to disable the board. As an alternative to a prompt and
count, pass an explicit `.js` roster containing `export default` followed by
strict JSON (optional trailing semicolon):

```js
export default {"agents":[{"agent":"developer","prompt":"Review this design","count":3}],"tools":["board_read","board_post"]};
```

A per-row `model` overrides `-p` and profile/global defaults. This command
rejects nonempty `providers.chatgpt.allowed_models` rather than bypassing it.
Count is 1–128 and `--concurrency 0` means all; positive `--max-turns` overrides
the profile limit. JSON reports one result or error per worker; interruption
reaps active workers and exits 130. The roster does not execute JavaScript.
No workspace tools, MCP, custom tools, skill preload or sessions.

## Request an isolated edit and review the patch

Use the foreground startup delegation setup above and an existing visible
`cwd`. Ask for `build: true` on `spawn_agent` or at the top level of `swarm_run`.
Only the built-in `developer` qualifies, not an installed profile by that
name. Both the session and the effective profiles must allow at least one
reader and one writer. A build team has exactly two workers, with independent
copies. The startup offer is a ceiling, not approval to build; review each
call's source, tools and optional test. Builders cannot be continued or
run in the background, and are not available through `ask`, standalone `swarm`,
explicit `--tools`, or a grant from saved history. This example assumes your
`repo` directory contains a small `tests/check.py` that you trust.

```json
{"agent_name":"developer","prompt":"Update the greeting, then run the approved check.","cwd":"repo","build":true,"test_command":"python3 tests/check.py"}
```

Each worker gets a private, bounded snapshot (4,096 entries, 24 levels,
8 MiB per file, 32 MiB total). It excludes hidden and known credential/cache
names, links and special files; hard links, mount crossings, unsafe modes or
an unstable tree can cause refusal. Keep the source quiet during capture and
share only material meant for disclosure: name filters are not secret detection.
Writes are unique literal replacements or whole UTF-8 text files in existing
directories, up to 16 KiB before escaping per original or changed file, on
visible ASCII paths. No deletion, mode changes, binary patches or wildcards.

The optional `test_command` needs `shell` in both profiles. Only `python3`
followed by one space and a visible relative `.py` path is accepted (no flags,
arguments, quoting or shell expansion). A worker can run it once, and that
attempt freezes further writes even on failure. Tests use trusted system
Python 3.14 with `-I -S -B`, a minimal environment and OS isolation. The
supported Linux x86-64 runtime needs Landlock ABI 6+, seccomp and the supported
Python runtime layout (including `libffi.so.8.5.3`); otherwise it refuses.
No subprocesses, network, test file writes, third-party packages or general
host path metadata queries. Some file-open errors can still reveal whether a
known path exists. Limits are five seconds wall time, three CPU seconds,
256 MiB address space and 2 KiB of combined output. This is not a general
build environment or a virtual machine.

Use Ctrl+E to inspect the native receipt, not the worker's prose. A `verified`
patch is a complete unified diff from the private filesystem against the
pinned baseline; `empty` means no changes. Patches over 8 KiB per worker fail
rather than truncate. `test.status` is independent: tests can be changed by the
worker, and a pass is not approval to apply the patch. Review the full patch
against the current source and apply manually only if appropriate. The
supervisor cleans up normal or cancelled runs, but an uncatchable kill can
leave private scratch data. The original tree is never patched by the builder.

## Review direct file edits

For a preview use `--dry-run`; without it, review the diff before deciding:

```sh
./term-llm edit 'Capitalize the headings' -f notes.txt -f summary.txt --dry-run
./term-llm edit 'Clarify this paragraph' -f notes.txt:10-15 -c style.txt
```

`edit` sends the selected files, the request and explicit context to the provider
in one request, even on a dry run. It accepts 1–8 literal UTF-8 targets (256 KiB
each, 512 KiB total), without links. Line guards are inclusive and 1-based.
Multi-file edits and line guards use `replace`; `udiff` is for one whole file.
Up to four context files share 128 KiB with piped stdin. Defaults use the existing
`edit.provider`, `edit.model`, `edit.instructions` and `edit.diff_format` fields.
Only a fresh `y` after the complete review can apply the combined diff;
non-interactive calls only preview. The writer checks for concurrent changes,
preserves ordinary permissions and access ACLs, and attempts guarded rollback
on failure. A batch is not a filesystem-wide transaction: if rollback fails,
inspect the reported recovery files rather than retrying blindly.

## Run a JavaScript cell

Try `/code return [2, 3].reduce((a,b) => a+b, 0)` in chat. Local evaluation is
not sent as a chat message. `/code on` or `--tools spawn_script` gives the
model `spawn_script`, `wait_script` and `cancel_script`; `/code off` clears
cells and their store while leaving manual evaluation available. To admit
read-only host calls with this launch mode in `chat` or `ask`, explicitly
select `--tools spawn_script,read_file,grep,glob`. `all` does not opt in to
cell reads. The local and model cells in this mode can share session state.

For the installed-profile bridge, start fresh `chat @NAME`, decline the
startup offer and type `/profile code` before the first turn. Review the direct
and JavaScript tool lists and approve. If `/profile on` is active, turn it off
first. Use the existing `tools.enabled` and `tools.disabled` fields: a nonempty
allowlist in the manifest or preferences must include `spawn_script`; denying
any of the three cell controls vetoes the bridge. Explicit CLI tools or MCP,
startup prompts and restored history do not get this bridge. `/code off`
revokes the bridge but leaves direct profile tools; `/profile off` revokes
both. Conversation/route changes and exit revoke it too.

```js
const names = Object.keys(tools);
const schema = await describeTools(["read_file"]);
const result = await tools.read_file({path: "notes.md"});
if (result.isError || result.timedOut) throw new Error(result.text);
return {names, schema, text: result.text};
```

`describeTools()` also lists all admitted names and schemas. The bridge can
expose approved local readers and writers, eligible JSON scripts, skill
disclosures and profile-scoped session tools. File scope and separate approvals
still apply. There is no direct filesystem, network, shell, imports or recursive
cells, and the bridge does not expose memory tools, MCP or
worker lifecycle controls as JavaScript bindings. Ordinary calls return
`{text, isError, timedOut}`; authorization or transport failure can reject.
Only the outer call and cell receipt enter tool replay; a cell can deliberately
emit intermediate data. Do not put secrets into a cell or its store.

If the profile also declares `spawn_agent` and route and ceilings permit it,
`await swarm.run({agents: [{agent: "developer", prompt: "Post one observation"},
{agent: "developer", prompt: "Summarize the board"}]})` requests a separate
approved team. Optional top-level or per-row `model` pins obey the exact native
ChatGPT model and effort policy; a row can specify a positive `count`. Teams
have two to eight members under profile ceilings and only use the board, with
no workspace, build, wake or steering grants. Only one team can await
collection; it cannot run alongside individual workers. A `swarm_run` denial
vetoes this API. The typed receipt can explicitly omit oversized output.

Use `wait_script` with the cell ID to observe work and a **positive** wait to
allow host calls and their approvals. Expiry is not cancellation; use
`cancel_script` to stop. Admitted calls may outlast the observation window.
Esc while waiting on an approved team interrupts it; an unknown outcome is
not safe to repeat. Cancellation or timeout does not roll back real effects.
`load` and `store` stage bounded JSON state by key (`null` deletes); staged
changes commit on success only. Each QuickJS cell has two seconds of active
execution, excluding supported host waits; at most eight cells can be live.
The installed-profile bridge has a 180-second absolute deadline, up to 16 host
calls and 64 KiB of encoded replies per cell. Receipts can be clipped and are
not paginated. The bridge store is separate from the manual evaluator store.
This is not the Go WASM runtime. The [QuickJS-NG sources][quickjs] are vendored under
[`src/vendor/quickjs`](../src/vendor/quickjs) with their license.

[quickjs]: https://github.com/quickjs-ng/quickjs/tree/6d46d07d04041b40f4f49eaa7fdebe44c314c699

## Use skills and memory deliberately

List or inspect skills with `./term-llm skills` and `./term-llm skills show NAME`. Installed
skills use `${XDG_CONFIG_HOME:-$HOME/.config}/term-llm/skills/NAME/SKILL.md`
with `name` and `description` in `---`-fenced YAML and Markdown instructions
below. The CLI also checks `$HOME/.skills`; local `.skills` is opt-in via
`skills.include_project_skills: true` and never auto-activated. Unsafe or
malformed definitions are not activated. In chat, `/skills run NAME "argument"`
applies instructions to one turn. `--skills NAME[,NAME...]` preloads; `all`,
`*` and `+` offer discovery metadata only; `none` disables runtime actions.
`skills.always_enabled` does not preload or grant tools in this port. An
eligible installed-profile grant can separately approve `activate_skill` and
`read_skill_resource` for selected skills and referenced `.md` and `.txt` files
under `references/`. These actions disclose text, not run scripts or widen
file access. `--tools none` does not undo explicit skill preloading or discovery.

Trusted installed profile compatibility can read the profile's
`memory/personality.md`, `memory/core.md` and `memory/recent.md`; replacing the
profile prompt with `--system-message` skips those files. The startup memory
offer runs only fixed, eligible `scripts/memory_recall.py` and
`scripts/memory_inspect.py` under the installed bundle with system Python and
a minimal environment. Every call requires exact approval. `/profile on` can
also offer a declared `memory_write` script: updates need the expected
SHA-256 and the script must actually compare it and report success. `ok: false`
is a failure receipt, not a write. No fallback backend or hidden file edit.

For offline durable memory, use a separate explicit absolute private DB:

```sh
umask 077
work=$(mktemp -d)
./term-llm memory --db "$work/memory.db" --agent example fragments add fragments/notes.md --content 'Check the release checklist.'
./term-llm memory --db "$work/memory.db" --agent example search checklist --bm25-only --json
```

`memory --help` lists explicit fragment and insight operations; use `--agent`
for writes, including touch and deletion. Dry-run rolls back. This CLI creates
or opens v12 stores and uses local FTS5/BM25; no vector retrieval or automatic
model calls, mining, consolidation, directory mirror or prompt injection.
Updates remove stale vectors. For older stores, use the corresponding Go CLI
to upgrade a private copy; this CLI does not migrate memory. Credential path
filters are not a configurable secret detector. Keep the DB private and do
not put credentials in it.

## Resume a working conversation safely

Start a fresh eligible native `chat --session-db ./history.db --agent NAME`
(or eligible unnamed `chat`), without an initial prompt or replacement system
or skill instructions. Before the first turn **type** `/continuity on`, read
the disclosure and press `y`; pasted input is not consent. `/continuity status`
reports local state. This is separate from tool consent and ordinary transcript
storage. Before the first provider request, chat reserves a session and writes
its private checkpoint. If it cannot do both, the request is blocked.

- `/compact [GUIDANCE]` locally condenses older exchanges without rewriting
  the transcript or calling the model. Use short guidance to emphasize a goal;
  summaries are lossy and discarded details cannot be reconstructed.
- `/undo` and `/redo` move the saved context by a completed turn with continuity
  enabled. Undo cannot cross the retained compaction boundary; a new prompt
  from an undone position branches instead of rewriting the original. Use
  `/fork` or redo to the tip before compacting an undone path.
- `/fork` saves a separate conversation through the current point without
  sending anything. `/tree` lets you choose an earlier completed turn to branch
  from. Without continuity a branch is transcript-only. A branch does not
  copy permissions or files; operational commands can refuse while work is active.

After interruption restart in the intended workspace with the **same explicit
DB and owner**, for example `chat --session-db ./history.db --resume='#1'`.
Bare `--resume` selects the latest eligible session. Cold resume without a
prompt sends nothing; the interactive `/resume` browser cannot rebind an
operational conversation. A companion is bound to the database identity,
session, profile and installed root, exact route and saved revision. Current
configuration governs access. Do not adopt a conflicting route or system,
agent or skill override, or move the companion to another database or profile.

The private companion beside the DB (mode `0600`) may hold up to 32 exchanges
and 64 KiB of filtered context. It can retain eligible completed read, write,
edit and search pairs with their matching call/result IDs, plus bounded
screened action, worker and steering receipts. Later requests can send the
retained subset to the selected provider **as history, not authorization**.
Filters cannot catch all secrets. No credentials, raw reasoning, attachments,
permissions, raw scripts or live handles are restored. No action runs again
automatically.

**Check the actual workspace before retrying.** A tool can have finished even
if the containing reply was never saved. `outcome_unknown` means it may or may
not have acted, or could have stopped partway through. A saved steering record
is not proof of delivery. Undo and redo change conversation context, not disk
or already delivered messages. Missing companions leave ordinary transcripts;
stale, damaged or mismatched state is not accepted as current. On an unconfirmed
save, restart with the original DB and verify before proceeding. Unreferenced
private scratch files from interrupted replacement are not loaded.

`/continuity off` stops capture and attempts to remove the companion, not the
transcript; retry if removal was not confirmed. `/new` and `/clear` drop the
opt-in for the next conversation. None of these retracts prior provider data
or undoes tool effects.
