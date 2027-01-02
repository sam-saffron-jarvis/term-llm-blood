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

### Agent tools in `ask`

As in Go, `ask @NAME` and `ask --agent NAME` offer the tools the profile
enables, without a `--tools` flag:

- `tools.enabled` is offered as listed. `spawn_agent` brings `wait_agent`,
  `continue_agent`, `cancel_agent` and `list_agents`; `spawn_script` turns on
  Code Mode. A profile with only `tools.disabled`, such as the built-in
  `developer`, gets every standard tool except those. Neither list means no tools.
- `--tools LIST` **replaces** the profile's lists, and `--tools none` offers
  nothing. The other profile settings below still apply.
- `agents.preferences` can set the provider, model, tool lists, MCP servers,
  extra shell patterns, spawn limits, allowed models and turn limit, with Go's
  replace-or-append rules. `allowed_models` restricts the route of any agent.

Offering a tool does not approve it. Writes, edits and shell commands still ask,
through the Guardian by default; without a terminal, a manual prompt is a
refusal. If the Guardian is unavailable and you passed neither `--tools` nor
`--approval`, `ask` warns and continues in prompt mode. Reads of the current
directory do not prompt, so use `--tools none` if a profile must not see it.

- `shell.allow` patterns and exact `shell.scripts` commands run without asking.
  Every part of a pipeline or command list must match. In `ask` and `chat`, a
  leading literal `cd DIR &&` is resolved before approval; the native workspace
  check applies to the resolved directory. The original call is retained in
  replay. A model-supplied nonempty `env` requires review of the complete
  invocation. Blood does not infer pattern grants from comments, escaped
  continuations or ambiguous quoting. It does not expand `~` in this approval
  path, or ignore an explicit working directory for an absolute `cd` operand.
  Exact script matching trims POSIX shell whitespace only. In
  auto mode, patterns that can run arbitrary code (interpreters, `find`, `make`
  and the like) go to the Guardian anyway, as does every pattern when
  `guardian.classify_all_shell` is set.
- `read.dirs` adds read-only directories, and `workspace: none` stops the
  current directory being readable. Neither grants writes. Credential and
  private-state paths stay protected, even under `read.dirs: [/]`.
- `include` appends files from the profile directory to the system prompt.
  A link, absolute path or `..` is skipped with a warning. In `ask`,
  `{{file:...}}` recursively includes files relative to the including file;
  cycles and excessive nesting fail before the provider call. A missing inline
  include stays literal. The template does not expose arbitrary `{{env:...}}`
  values. Installed interactive profiles retain their narrower include rules.
- `mcp` starts those servers from your MCP configuration when `--mcp` is not
  given. Unknown or restricted servers are skipped with a warning.
- `spawn.allowed_agents` and `spawn.max_parallel` limit delegation.

Blood does not provide everything Go's schema can declare. `ask` warns and
continues without unsupported settings such as custom tools, `output_tool`,
`on_complete`, handover settings and memory insights. Malformed values and tool
names Go does not know are errors. When the profile enables project instructions,
`AGENTS.md` can be included in the system prompt; it does not grant any tools.

Native managed-child delegation in ask and chat uses profile, model, depth
and workspace checks. A managed child can hand over under the configured
provider rule independently of its parent. Its result and status report
`model_handover` (source and target identity, refusal type and code, but no
provider explanation). Continuing a saved child uses the committed target;
the new generation reports a handover only if it switches again. The older
scoped worker path and its approval rules are separate: `--yolo` does not grant terminal-only worker or installed-profile
consent.

### Managed child approvals

Managed `spawn_agent` children and `swarm.run` members can request approval
from the parent terminal in ask or chat. The prompt identifies the worker,
working directory and exact arguments. An explicit `y` authorizes only that
request, not reusable workspace trust. The child receives the decision over
its own private channel, not a terminal or a model-visible token. Declines,
missing terminals, expired or malformed requests, and parent shutdown fail
closed; a swarm member's approval is also bounded by the cell lifetime.
Guardian and workspace restrictions still apply.

Unlike Go, this prompt does not remember directory grants. Ask services child
prompts while observing or draining managed work; a detached prompt can wait
until the next lifecycle boundary. A descendant without an immediate
terminal-owning parent cannot request interactive approval.

### Managed child continuation

`continue_agent` resumes the same child ID and handle with a new generation,
using committed child turns and paired tool calls and results, not parent
history. It rechecks the current profile, model and depth restrictions, and
approval mode. A steering label becomes effective only after the running child
acknowledges the instruction; `pending_label` marks a requested label that is
not yet effective.

The runner checkpoints a private text transcript up to 512 KiB, strips system
messages and reasoning, and never executes old tool calls again. If the
checkpoint is missing, too large, or invalidated by an incomplete tool batch,
the host refuses to restart that child from its original prompt. Sessions
without a session store use transient checkpoints. A fresh managed chat with
an explicit session DB uses the Go-compatible schema with checkpoints in
`blood_agent_history`. Legacy databases are not implicitly migrated, and Go
does not read this private checkpoint table.

`wait_agent` supports collect and peek in ask and chat. Waits bound observation,
not execution. Excess ordinary launches queue after admission, retaining their
parent, generation, route and approval scope; Stop cancels queued work without
starting it. Detached results remain collectible within the child scope.
Ordinary ask drains outstanding children without more inference; a delegated
ask may continue with a lifecycle notice for its descendants.

Terminal chat with `--session-db` wakes when all direct children finish, for
`notify_when_done`, or when an exact-generation `wait_agent` watch is satisfied.
On cold resume, explicitly include `--tools=wait_agent` (and optionally
`list_agents`); saved history never grants launch capability. Managed delegated
asks have volatile child scope: they can wake on completion, but cannot create
a durable watch without a store.

Pending durable notifications can be rediscovered on restart. Go leases the
turn and acknowledges successful settlement. Blood atomically claims the
notified generations before dispatching the first valid tool batch or after
a visible reply without tools. It does not retry a wake after a tool may have
run, even if a later continuation fails. Earlier transport failures leave a
chat wake pending. Automatic chat replies are not saved as Go's
`goal_steering` transcript exchanges.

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

An installed profile's `search: true` setting is inactive in native chat,
even if `--tools` selects file tools. This stricter-than-Go boundary does not
change built-ins, ask, or independent CLI search selection where supported.
A named installed profile never falls back to ungated model-driven skill
activation. Consented installed-profile and legacy team results go to the
model only within the approved turn; `/profile off` cannot replay earlier
private tool or skill content. Separate operational-continuity consent can
retain eligible native file-tool pairs as historical evidence, not grants.
This does not change ordinary native-tool, swarm, or Code Mode history.

Custom tools use the existing `tools.custom` declaration with `call: json` and
supported input schema keywords. Each call shows the validated arguments,
bundle-relative Python entry point and SHA-256 of the pinned script sources,
including eligible siblings. Input is JSON on stdin, not shell interpolation;
execution is bounded to 60 seconds and 64 KiB of script output. **The sanitized
environment is not a sandbox:** these scripts run with your OS permissions.
Do not approve untrusted code or disclose material you cannot send to the model.

### Project instructions

`agents_md` accepts `true`, `false`, or `auto` (the default). In `auto`, a
profile's effective `write_file`, `edit_file`, or `shell` tools enable automatic
append; an invocation's `--tools` does not decide it. An explicit
`--system-message` overrides automatic append. Explicit `{{agents}}` expansion
is separate. Project instructions do not grant tools.

The user-level `${XDG_CONFIG_HOME:-$HOME/.config}/term-llm/AGENTS.md` comes
first. Only that file interprets `[[[provider:model]]]` gates. From the Git
root through the working directory, `AGENTS.override.md` takes precedence over
`AGENTS.md` at each level. Outside Git, the hierarchy is just the working
directory. If it contains neither file at any level, the first fallback found
while searching upward is used: `CLAUDE.md`, `.github/copilot-instructions.md`,
`.cursor/rules`, `CONTRIBUTING.md`, then `.github/CONTRIBUTING.md` at each level.
Documents are joined with `---` separators.

Unlike Go, Blood skips documents over 1 MiB, nonregular files, and symlinked
project files or hidden fallback directories. An unreadable or oversized
override does not hide the adjacent regular `AGENTS.md`.

### Conversation time and planning

Profiles with `time_grounding: true`, including Go's time-aware built-ins,
attach an immutable local start time to a new conversation. Ask, chat and
managed children keep that value across tool calls. Canonical saves mark it
as `conversation_start` so resume, saved-chat switches and branches preserve
it; old transcripts without a marker are not given a new time on resume.
Legacy databases are not migrated implicitly.

The built-in developer profile adds planning guidance only when `update_plan`
is callable. The guidance is request context, not a transcript row or a tool
grant. Chat Completions folds developer context into the following user
message; Responses retains the developer role. Blood retains the live
position of planning guidance, but does not persist Go's full
`turn-context.v1` history or the guidance withdrawal notice across restarts.

### Goals and handover in chat

- `/goal` (`/g`) supports an inline objective and `set`, `status`, `pause`, `resume`,
  `clear`, and `edit`. `--budget`, `--token-budget`, and `--tokens` take a positive
  token limit. Goals are saved in Go's `sessions.goal` field on canonical stores or
  the supplemental goal table on legacy Blood stores, even before a first inference.
  Without storage a goal is local to the current conversation. Editing an existing
  goal preserves consumed usage and an omitted budget; a saved exhausted goal must
  have its budget updated before it can resume. Unlike Go's active goal loop, native
  Blood chat currently does not generate automatic goal steering or update the budget
  from inference usage.
- `/handover` (`/ho`) can generate a briefing with the outgoing provider or reuse the
  last reply in light mode. The preview offers **Confirm handover**, **Add
  instructions**, and **Keep chatting**. Confirming creates a new saved chat, carries
  only the bounded briefing and acknowledgement, and sends the recipient's default
  prompt (or the standard continuation prompt). Cancelling never creates a target
  session or contacts the recipient; as in Go, an active source goal can be paused
  while preparing the preview. Pasted invocations, buffered Enter, and a clipped
  confirmation cannot consent.
- Native handover can select another model on the current provider. Other providers
  require a separate chat launch. The recipient uses their resolved system prompt in
  the current process, but source tool grants are dropped and stored dialogue does not
  grant permissions or install a profile on cold resume. File handover falls back to
  compression because native chat does not assign a per-session handover file; a
  configured handover script is not run. The prior session is left in storage without
  modifying its transcript or marking it complete.

## Control what tools can do

- `--tools none` disables local tools. A comma-separated list can select just
  `glob,grep,read_file`; the current directory is the default root and ordinary
  reads can reach the model without another prompt. `manage_workspace` lists,
  grants and revokes additional roots for the live session. It is offered
  alongside path-capable tools, except in yolo or with `workspace: none`.
  Adding a root requires explicit confirmation; an additional grant can be
  revoked without a second prompt. The primary root is not revocable.
  Unlike Go, Blood starts from the launch directory, does not automatically
  promote an approved subdirectory to its Git root, and does not persist grants.
  Workspace and protected-path checks still apply to every request.
- `grep` uses ripgrep from a fixed system path, including standard Homebrew
  locations on macOS, never from the workspace or arbitrary `PATH` entries.
  Workspace and protected-path checks still apply, and files over 256 KiB
  are skipped. Output escapes terminal controls and bidi marks and fits in
  50 KB. Unlike Go, there is no standalone regexp fallback or intent reranking;
  retries still use ripgrep and can differ in pattern dialect and diagnostics.
- `--tools all` (or quoted `'*'`) selects the standalone Go set documented in
  `ask --help`; optional `spawn_script` and `inspect_media` require explicit
  selection. MCP has its own selection and approval rules. `view_image` sends
  image bytes, `show_media` previews local PNG or UTF-8 text, and `inspect_media`
  uses `/usr/bin/ffmpeg` and `/usr/bin/ffprobe` for metadata and bounded video
  samples, not audio replay. Tool attachments total at most 1 MiB, subject to
  a lower provider request limit. `image_generate` uses this binary's delegated
  image command, with at most one input and a new output in the workspace.
- `write_file` and `edit_file` do scoped writes. Direct edits replace the first
  match according to the edit tool's matching rules; use enough context to
  identify the intended passage. New files get mode `0644`; overwrites retain
  ordinary permission bits. Both tools reject unsafe links. Rich ask and chat
  show a diff for small changes; `ask --json` emits a separate `diff` event.
  The diff is not part of model history. `unified_diff` supports multiple hunks
  on one existing file, not fuzzy matches, creation, deletion or multi-file
  patches. Shell uses `/bin/sh -c`
  with a minimal environment and bounded capture. Its starting directory is
  scoped, but the command is **not sandboxed**. `ask_user` prompts at the terminal.
- `initiate_handover` changes subsequent system instructions and
  `run_agent_script` runs an approved installed script. Both use the trusted
  installed agent directory, not project paths or the full Go agent runtime.

Fresh `ask` and `chat` default to Guardian auto review for `shell`,
`write_file` and `edit_file`. Use `--approval prompt` for manual decisions or
`--auto` for explicit Guardian review (`yolo` is described below). Precedence is the CLI, then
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
workspace and approval checks still apply. Unlike Go, Blood uses a bounded
projection of authored user text, visible assistant text and current action
arguments rather than the full request history. Duplicate decision keys,
missing assessments, and approvals without retained user evidence fail closed.


Guardian is not a blanket grant: it reviews each eligible call; scripts, MCP
calls, diffs, handovers, image generation, workspace changes and worker
launches still need their own interactive decisions. Approval menus do not
save remembered command, file, directory or project grants. Review the complete
arguments and trusted scope; if the terminal cannot show them, approval fails
closed. A headless `ask --approval prompt` denies shell commands that need
confirmation. Use Ctrl+O for Inspector and Ctrl+E for expanded details.

### Classify backend

`guardian.backend: classify` asks a TypeSafe System One classifier three
questions about each action (risk, authorization, policy veto) and allows it
only when all three pass at `guardian.classify.min_confidence` (default 0.15).
An optional LLM fallback decides whatever the classifier denies or fails on:

```yaml
approval: {default_mode: auto}
guardian:
  backend: classify
  fallback: {provider: chatgpt, model: codex-auto-review-medium}
proxy: {url: https://proxy.example, token: "<scoped client token>"}
default_provider: chatgpt
```

- A classifier allow is final. Without a fallback, its denial is too.
- A fallback that fails never overturns a denial. If both the classifier and
  the fallback fail, or a reply is malformed, the action does not run.
- The classifier is chosen by `guardian.classify.provider`, then
  `classify.default_provider`, then the proxy's default, then `typesafe`. A name
  bound to the proxy is never replaced by a local key when its grant is missing.
- Direct use reads `classify.providers.<name>.api_key` (literal or `${VAR}`),
  or `TYPESAFE_API_KEY` for the built-in endpoint. Only `type: typesafe` is
  implemented.
- Each escalation is appended to
  `~/.local/share/term-llm/guardian/escalations.jsonl` (under `XDG_DATA_HOME`
  when set). The records contain conversation evidence. Set
  `guardian.fallback.log_path` to another absolute path, or to `off`.

### Yolo

`--approval yolo` or `--yolo` runs `shell`, `write_file`, `edit_file` and
`unified_diff` without review or prompting, including without a terminal.
Other consents still ask. It is never a configuration default, and resuming a
saved chat does not accept it. In chat, Shift+Tab leaves yolo for prompt mode;
it does not switch back into it.

### Web search

`ask -s` and `chat -s` enable search; ordinary new chats enable it by default,
and profiles can set `search: true`. `--no-search` overrides both defaults.
`--no-web-fetch` hides the external `read_url` tool. On supported routes,
`--native-search` forces native search and `--no-native-search` selects
external search instead. Code Mode web callbacks are not yet available.

External search defaults to Exa MCP, and URL reading defaults to Jina.
Configure them under `search`. `read_url` only accepts public HTTP(S) targets;
address checks apply at every hop and redirects from a configured Reader are
refused. A custom Reader URL is not permission to fetch private targets.

### Plan, output and media limits

The model can update its checklist with `update_plan`. Successful updates are
recorded as tool calls and results, but Blood does not yet persist a separate
plan snapshot or restore it across compaction. `tools.max_tool_output_chars`
limits plain native receipts before model replay (20,000 by default; nonpositive
values disable this pass). It is separate from shell capture limits; automatic
output spill and Go's automatic model-based compaction are not implemented.

Approved native image and sampled JPEG results reach the model alongside the
matching tool calls in the active turn. Blood does not restore these attachments
from saved history, replay Go media artifact references, open active HTML or
return optional audio samples in `inspect_media`.

## Delegate a task

### Native CLI child lifecycle

A child admitted by the shared `ask` and `chat` runtime uses its own agent
instructions, provider/model, tool selection and turn grant (500 if the profile
sets none). It inherits the effective approval mode and model ceilings, not the
parent's tool grants, conversation or past approvals. The child's working
directory must be the pinned primary directory or a verified descendant; Blood
does not follow symbolic links or mounts here. This is stricter than Go's
general `cwd` selection. Nesting consumes the inherited depth allowance.

Starting a child does not approve its tool calls. In auto mode, Guardian can use
only the actual parent user text as human evidence, not a model-authored child
assignment. A child that would need a terminal decision fails closed; sharing
the parent's interactive approval transport or prior grant cache is not yet
supported. Configured read directories and shell allowlists still apply.
An approved shell command is not a filesystem sandbox.

Active children can be steered, cancelled and collected by native ID or handle.
A spawn wait is a caller budget, not a child execution deadline. Default
`ask` and interactive chat can retain child records in memory without opening
a session database; explicit `ask --no-session` disables that addressable
scope. The shared runner does not yet support continuing a stopped child with
saved tool history or automatically waking its parent. Human Stop cancels live
cells and workers without clearing already committed state or rolling back
effects. The private-worker supervisor cleans up the approved command group
when the worker dies; it is not a general sandbox for shell commands.

**Legacy scoped reader mode.** `chat --tools spawn_agent,read_file` can offer an installed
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
`tools.enabled`, and `spawn.max_parallel` (1–32). `spawn.max_swarm_parallel` must be
at least 2 if set. Press `y` to grant the displayed tools; Enter or Esc declines.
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

An optional per-row `name` replaces the automatic roster-position ID (`w01`,
`w02`, …). Names start with a letter, contain at most 32 ASCII letters, digits,
hyphens or underscores, and are unique regardless of case. `all`, `parent`, and
`system` are reserved. Use names on single-member assignments. Messages that
name other members reach their conversations at the next turn boundary.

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

Start with `term-llm ask @developer` or `term-llm chat @developer`. When the
profile enables Code Mode, the model gets `spawn_script`, `wait_script` and
`cancel_script`. A cell sees only the host bindings admitted for that turn;
`Object.keys(tools)` lists them and `await describeTools([name])` describes
selected names. Calls through a cell use the ordinary tool permissions and
workspace checks. Enabling cells is not itself permission to edit, run shell
commands, delegate, or call a remote tool.

In chat, `/code return [2, 3].reduce((a,b) => a+b, 0)` is a local calculation,
not a message to the provider. `/code on` and `/code off` are Blood-specific
controls for the legacy local bridge. To select only read callbacks there,
use `--tools spawn_script,read_file,grep,glob`.

Code Mode evaluates JavaScript in a fresh executable image, not the CLI's
address space. macOS workers use deny-by-default Seatbelt; Linux workers use
deny-by-default seccomp and need `/proc/self/exe` to start the running binary.
Workers receive no parent environment or provider credentials. The inputs are
the code, its authorized snapshot and tool roster. A private socket carries
worker packets; on Linux, an admitted cell receives tool replies through a
sealed read-only mailbox. Guest code has no direct file, network or process
access. Only admitted tools can cross the bridge, and the host still enforces
workspace and approval checks. If isolation fails, the cell does not run.
Inline swarm manifests use the same worker with no state, roster, mailbox or
external imports. Go uses QuickJS in wazero; the Blood port instead depends on the
native engine and these OS isolation boundaries.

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

`describeTools` takes an explicit list; pass `Object.keys(tools)` to describe
all visible bindings. Ordinary native results use `{text, isError, timedOut}`;
MCP results can include `{content, structuredContent, isError}`. Authorization
or transport failures can reject. Only emitted output and receipt metadata
enter model replay; do not put secrets into a cell or its store.

### Run a swarm from a cell

`chat @developer` does not require the separate installed-profile startup
consent to list its native lifecycle tools. Tool and workspace policies still
apply to every admitted call. Ask `@developer` to run a swarm, or type `/swarm <task>` in an eligible chat.
The chat command supplies coordination guidance for one turn, not extra
permission. `swarm` is available only in an eligible async cell with native
`spawn_agent` and `wait_agent` and a remaining child budget. Start with
`return swarm.help()` (or the `tools` and `examples` topics).

```js
return await swarm.run({agents: [
  {name: "in1", agent: "developer", prompt: "Check inputs. Post error findings to err1."},
  {name: "err1", agent: "developer", prompt: "Check error paths, including posts from in1."},
], concurrency: 2});
```

A roster has up to 128 members. Each assignment accepts `agent`, `prompt`,
optional `name`, `count` and `model`; a per-row model takes precedence over
the roster default, subject to child and ancestor model rules. An optional
`concurrency` or `max_turns` can lower, not raise, host grants. Members cannot
spawn more children. Invalid rosters fail before launch: `swarm.run` rejects
with `error.code === 'invalid_swarm'` and a reason in `error.message`. A
member preflight error names the roster ID and agent (for example, `swarm
preflight w02 (reviewer): …`). In the cell receipt, these calls are marked
`not_dispatched`; no member of that roster started. Inline `source`
can evaluate a JavaScript module in an isolated worker, with no imports,
files or permission grants. The native `spawn_agent` description points to
`swarm.run()` only on turns where the cell binding is available. Fixed swarm
members never receive agent lifecycle tools. Ordinary children retain their
configured lifecycle tools at zero inherited spawn budget, but another launch
will be denied. Children do not receive `ask_user`; they can relay questions
to the parent in their final result.

Workers always receive `board_read` and `board_post` in native Code Mode, plus
any custom tools declared by an inline `source` manifest. Top-level `tools` is
not accepted. The standalone command accepts `--swarm-tools` as an exact
override. `board_read` pages at most 40 posts and can wait up to five seconds;
an explicit `after` can replay posts without rewinding a worker's read cursor.
Posts naming other members are also delivered between turns. A peer batch
shows the latest 20 posts; delivery stops after 50 batches, but all messages
remain visible through `board_read`. A board read can satisfy pending delivery.

The launching agent can inspect and steer its own session's swarms:

```js
const [latest] = await swarm.list();
const page = await swarm.read(latest.id, {after: 0});
await swarm.post(latest.id, {to: ['err1'], message: 'Skip the parser; in1 has it.'});
```

Pass `page.cursor` as the next `after` if `page.more` is true. Parent posts
can target `'all'` or exact member names and arrive as separate `[Swarm parent:`
messages. They do not grant permissions. `board_posts` in the run receipt
always counts worker posts only; the receipt ID is the board ID. Finished
boards are read-only and retain the last 200 worker and parent posts, up to
eight finished swarms while the session runtime is live.

Port gaps: the standalone manifest reader only handles static JSON and built-in
tool names; executable standalone manifests are not implemented in Blood. The native shared
board still caps total records at 1,024, including system posts. The separate
approval-gated chat bridge has named members and peer delivery, but not the
native Code Mode parent board API. `serve` does not yet have Go's live native
swarm board binding or retained Web Activity board data. Swarm provenance is
preserved in the private child checkpoint and stripped from provider payloads;
Blood does not yet write these delegated child turns as Go `messages` rows or
project them into the web transcript.

The swarm receipt lists members in assignment order and counts successful
worker posts separately from system messages. Member failures are reported
in the receipt; check the overall status and each member. If `result_pending`
is set, use `wait_agent` with the native `agent_id` and `mode: 'collect'`, not
the roster ID such as `w01`. The standalone `swarm` command has the narrower
route and roster support described above.

#### Custom tools in inline source

An inline source plan can declare custom tools with descriptions and object
schemas. Admitted board and custom tools follow the worker's configured tools
in provider requests. Each custom call receives schema-validated arguments
and `{id, state}` in a fresh, isolated module with no imports or parent tools.
Calls run one at a time across the swarm and commit state only after a
successful JSON result. Each swarm invocation starts with fresh state.

Blood accepts the same bounded object-schema subset as profile tools, not
Go's full JSON Schema dialects. References and arbitrary regular expressions
fail preflight. The encoded `swarm.run` request is subject to the cell bridge
packet limit. The custom tool's argument and state bootstrap share a 64 KiB
frame; result and state are each bounded to 64 KiB and must fit the combined
response frame. The standalone `swarm` command still uses its static subset.

Collapsed chat rows show the validated label, cell ID and observed status.
Expand the row for source and output.

An unknown outcome is not safe to repeat. Cancellation or timeout does not
roll back real effects.
`load` and `store` stage bounded JSON state by key; staged
changes commit on success only. `store(key, null)` stores JSON null;
`store(key, undefined)` deletes the key. Mutating a value returned by `load`
changes that cell's local object but does not commit the change without `store`.
Unsettled timers, failure or cancellation prevent a commit. `sleep(ms)` accepts
fractional milliseconds from 0 to 1000 and resolves to `null`. Each QuickJS cell
has two seconds of active execution, excluding supported host waits; at most
eight cells can be live. The guest request ceiling is 64, and the native host
bridge still imposes separate, stricter tool call and reply limits.
The older installed-profile bridge has separate deadlines, reply limits and
a separate store.
This is not the Go WASM runtime. The [QuickJS-NG sources][quickjs] are vendored under
[`src/vendor/quickjs`](../src/vendor/quickjs) with their license.

### Script tool results

`spawn_script`, `wait_script`, and `cancel_script` send visible text followed by a newline and a compact JSON receipt. Use `cell_id` from that receipt; handles are random and not sequential. A positive wait may yield without cancelling. Use another wait to drain unread text (`has_more_output`); completed tool calls are not repeated in later pages. Cancelling a cell discards its staged state and never authorizes replay of a call marked `outcome_unknown`. Successful terminal receipts report `state_committed` and `state_bytes`. Audit entries identify nested tool calls but omit private arguments and approval details.

The bridged worker streams text while a cell runs and briefly coalesces bursts before returning. It retains at most 32 KiB of text per cell and can fail on the hard output cap rather than retaining the most recent tail as Go does. Provider output budgets page UTF-8 text and can carry explicitly emitted image parts. The port does not yet protect media URL boundaries. Cell ID uniqueness is process-local (unlike Go's optional durable reservation), and receipts do not yet report overwritten-state key conflicts between cells.

### Native cell lifecycle

`spawn_script` and `wait_script` observe cells; their `max_wait` does not cancel the cell. Each live session can own eight running cells and retain eight recent terminal receipts separately. When retention is full, a drained terminal receipt is evicted before unread output. Expired or unrecognized handles return `unknown`. Only explicit `cancel_script`, human Stop, or session shutdown discard staged work. Chat preserves committed state on Stop and supplies the next model prompt with a request-only `<live_code_cells>` roster.

The native Blood broker retains its existing 180-second absolute guest wall limit. It does not admit tool requests during a passive observation: a cell waiting on a native tool may need a positive `wait_script` to let the interactive host service approvals. The host can queue bounded guest text before the terminal packet, but unlike the pinned Go runtime it cannot continue admitting tool callbacks independently of the current observation. Session recall tools are not exposed inside cells, so there is no recall-bearing cell state to preserve or expire across turns. These limitations do not relax the operating-system sandbox or the tool approval boundary.

Pinned Go engine coverage in `internal/llm/codemode_turn_integration_test.go` requires cross-turn retention and model discovery. In contrast, the scripted v0.9.169 terminal `chat @developer --yolo` comparison returned `unknown` for the previous turn's handle and omitted the roster in two runs. Blood follows the engine's tested contract in this path.

### Host calls in a cell

Live `ask` and its private child runner use the approval-aware host bridge
for all model cells, including when no callbacks are available. Native
discovery sorts names, and MCP calls use their exact configured binding. A
denied approval does not dispatch the tool. Nested agent calls share the
same lifecycle as direct calls. `Promise.all` and `settleInOrder` let already
approved shell captures overlap, while preserving the result for each call.
Waiting on native child lifecycle calls or ordinary `swarm.run` no longer
blocks other callbacks in the same cell. Approval prompts are still sequential.
Cancel, Stop and deadlines stop supervised shell captures but cannot undo
an effect; calls with an uncertain outcome are not replayed. Cancelling an
observation does not undo a separately admitted child or watch.

Other native and MCP dispatch can still serialize, so the order of a read
and edit can differ from Go. Encoded arguments and replies have separate byte
limits. The older local `/code` broker remains read-only and serial; the
separately consented installed-profile team bridge retains its one-team limit.

### MCP in Code Mode

Foreground MCP tools appear in `Object.keys(tools)` only when the exact connected tool is offered to the session and permitted by its current MCP access policy. Inside `ask` and `chat` cells, tool calls use the same interactive approval as a direct MCP call; a noninteractive call cannot approve itself. The host checks access again after approval and does not retry an RPC whose effect is unknown. `describeTools([name])` returns input and output schemas and an opaque schema hash; the Blood MCP hash is local to the port, not comparable to Go’s process-local binding hash.

Blood snapshots descriptors when starting a cell, so a later policy change takes effect on dispatch, not by removing already-visible descriptors from that cell. Programmatic results preserve `content`, optional `structuredContent`, and `isError` when true. The bridge supports text, annotated text, resource links, embedded text resources and images. Unsupported binary blocks and oversized results fail without retrying the action. Unlike Go, MCP session connections do not hot-replace the tool catalogue. The existing standalone `/code` path still supports parameterless `describeTools()` for its local read-only catalogue; model bridge calls require explicit names, as in Go.

Tool images enter the guest as `{type: "image", mimeType, handle}`, not raw
bytes. Call `image(block)` or `image(handle)` to attach that image to the next
provider observation; only the original live cell can use the handle.
`image()` also accepts inline base64 PNG and GIF. Raw JPEG and WebP from
cells or MCP are not decoded by an external program; those inputs fail closed.
Already-decoded images from an approved `view_image` can be emitted. Images
share the 1 MiB process-local provider attachment budget; omitted emissions
are reported in receipts. Unlike Go, Blood does not materialize them in the
uploads cache.

[quickjs]: https://github.com/quickjs-ng/quickjs/tree/6d46d07d04041b40f4f49eaa7fdebe44c314c699

## Use skills and memory deliberately

List or inspect skills with `./term-llm skills` and `./term-llm skills show NAME`. Installed
skills use `${XDG_CONFIG_HOME:-$HOME/.config}/term-llm/skills/NAME/SKILL.md`
with `name` and `description` in `---`-fenced YAML and Markdown instructions
below. The CLI also checks `$HOME/.skills`; local `.skills` is opt-in via
`skills.include_project_skills: true` and never auto-activated. Unsafe or
malformed definitions are not activated. In ordinary `ask` and `chat`, an inline
`/NAME` word can load instructions for that turn; a leading slash is reserved
for command syntax, and `$NAME` is ordinary text.

Chat supports `/skills list`, `/skills show NAME`, `/skills run NAME [args]`, `/skills
NAME [args]`, and exact `/<name> [args]`. `/skill` and `/sk` are aliases. Names that
coincide with built-in commands or aliases still use `/skills run`; `user-invocable:
false` blocks explicit runs. Completion and metadata views never load skill
instructions. A main-context invocation adds instructions only to its turn, with a
registry source label rather than the physical path on the wire.

Blood does not yet run Go's isolated skills or accept skill-declared MCP, custom
tools, or model/agent overrides; `allowed-tools` restrictions are enforced for
`serve web` `/v1/sessions/<id>/skills/invoke` and continue to fail closed in CLI
`ask`/`chat`. Unsupported manifests continue
to fail closed; `/skills active` reports no isolated runs and `/skills cancel ID`
cannot cancel unrelated agents. Skill Code Mode modules retain their existing
admission rules; pasted or deferred invocations cannot authorize module admission.
Changes to skill files require reopening chat to refresh the launch catalog.

`--skills NAME[,NAME...]` preloads instructions; `all` (or quoted `'*'`)
forces discovery, `NAME,+` preloads and enables discovery, and `none`
disables skills. Discovery puts eligible names and descriptions in
`<available_skills>`. An eligible catalog can expose `activate_skill` and
`search_skills`. Activation lists bounded regular files under `references/`,
`scripts/` and `assets/` without reading their contents or granting access.
Implicit profile preloads in Blood can only use user-installed skills, and
`never_auto` also vetoes model activation. Unsupported execution requests in a
bundle (including script, MCP and fork requests) fail closed.

An activated skill can declare `code-mode` with `module`, `files`, optional
`types` and `requires.tools`. In a bridged cell, `await import('skill:NAME')`
loads its admitted snapshot, without filesystem access. Explicit preloads
and model `activate_skill` can admit a snapshot for the session; chat
`/skills run` admits it for that turn. Listing, searching and inline `/NAME`
text do not admit code. Reactivation, expiry, revoked trust or a required
binding change can prevent a cell from importing an earlier admission.

Project modules require project discovery plus
`skills.allow_project_code_modules: true` or current yolo mode. Dependencies
are not tool grants. A snapshot is limited to 32 source files and 1 MiB total,
plus a 64 KiB declaration file. Blood rejects symlink components and non-UTF-8
source and also bounds worker loader exchanges. Imports cannot traverse out
of the declared snapshot or load other skills, arbitrary local files, or
network/Node modules. The older `/code` route and separately consented
installed-profile skill-reference feature do not import modules.

An eligible installed-profile grant can separately approve `activate_skill`
and `read_skill_resource` for selected skills and referenced `.md` and `.txt`
files under `references/`. These actions disclose text, not run scripts or
widen file access. `--tools none` does not undo explicit skill preloading.

Trusted installed profile compatibility can read the profile's
`memory/personality.md`, `memory/core.md` and `memory/recent.md`; replacing the
profile prompt with `--system-message` skips those files. The startup memory
offer runs only fixed, eligible `scripts/memory_recall.py` and
`scripts/memory_inspect.py` under the installed bundle with system Python and
a minimal environment. Every call requires exact approval. `/profile on` can
also offer a declared `memory_write` script: updates need the expected
SHA-256 and the script must actually compare it and report success. `ok: false`
is a failure receipt, not a write. No fallback backend or hidden file edit.

For durable memory, `memory` defaults to Go's `$XDG_DATA_HOME/term-llm/memory.db` (default `~/.local/share/term-llm/memory.db`), or pass `--db PATH` to target an isolated private DB:

```sh
umask 077
work=$(mktemp -d)
./term-llm memory --db "$work/memory.db" --agent example fragments add fragments/notes.md --content 'Check the release checklist.'
./term-llm memory --db "$work/memory.db" --agent example search checklist --bm25-only --json
```

`memory --help` lists explicit fragment and insight operations; use `--agent`
for writes, including touch and deletion. Dry-run rolls back. This CLI creates
or opens Go v12 WAL stores (auto-migrating historical Go v0–v11 memory stores
to v12 on open) and uses local FTS5/BM25; no vector retrieval or automatic
model calls, mining, consolidation, directory mirror or prompt injection.
Updates remove stale vectors. Credential path filters are not a configurable
secret detector. Keep the DB private and do not put credentials in it.

## Resume a working conversation safely

During a live chat, later requests on the same provider, endpoint and model
can include completed tool calls and results as history, even if a later
provider response was cancelled. This does not execute the tools again.
Ordinary cold resume does not restore raw tool exchanges or old tool consent,
unlike Go's full replay. Only the protected continuity option below can retain
filtered operational context across a restart.

`session_search` and `session_read` for the current conversation are offered
only when a durable bound session has a current, persisted compaction boundary.
They recheck the scope on each call and return bounded, redacted results from
that exact session. Unlike Go, Blood uses chronological literal matching and
run-local cursors. No automatic compaction or new Code Mode or child recall
access is implied. This is separate from installed-profile history access.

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
