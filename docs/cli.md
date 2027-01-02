# Use the terminal CLI

Run `./term-llm` from the [build directory](../CONTRIBUTING.md#build) to avoid
invoking another installation. `./term-llm help COMMAND` works without a
configuration. The examples below use Go-format YAML. Configuration checks, MCP
catalog management and usage reports are offline. Actual questions,
command suggestions and media requests send data to the selected endpoint.

[Ask](#ask-a-question-or-use-a-pipe) · [Chat](#chat-in-a-terminal) · [Shell commands](#preview-a-shell-command) · [MCP](#manage-mcp-connections) · [Loops and usage](#repeat-a-request-or-report-usage) · [Embeddings and audio](#embed-text-or-transcribe-audio-locally) · [Images](#generate-or-edit-an-image)

## Try a private configuration

This example uses a temporary home and the [sample Ollama configuration](../config.example.yaml).
It doesn't contact a provider. The subshell discards the changes when it exits.

```sh
(
  set -eu
  umask 077
  home=$(mktemp -d)
  trap 'rm -rf -- "$home"' EXIT
  export HOME="$home" XDG_CONFIG_HOME="$home/config"
  export TERM_LLM_CONFIG="$home/config/term-llm/config.yaml"
  mkdir -p "$home/config/term-llm"
  cp config.example.yaml "$TERM_LLM_CONFIG"
  ./term-llm config path
  ./term-llm config set exec.suggestions 2
  ./term-llm config get exec.suggestions
  ./term-llm config show
  ./term-llm doctor --only config --skip-deferred --json
)
```

For ordinary use, copy the example to a **new**, private `demo.yaml` and edit
`providers.ollama.model` and `base_url` for your trusted local server. Put
`--config ./demo.yaml` **before** the command. To use another route, see
[Providers and transports](providers.md). Never send private input to a server you
don't trust. An explicit config file does not redirect every data store.

- `config path`, scalar `get` and `set`, and `doctor` prefer `--config`, then
  nonempty `TERM_LLM_CONFIG`, then `$XDG_CONFIG_HOME/term-llm` (default
  `~/.config/term-llm`). They prefer `config.yaml` over an existing `config.yml`.
  Use the canonical `config.yaml` in an isolated XDG directory for Go comparisons;
  Go's path and override handling differs. `config path` doesn't create a file.
- `config show` is a credential-free projection, **not** a round-trip editor.
  `config get KEY` reads a stored scalar, not a default or environment override.
  `BLOOD_MODEL` and `BLOOD_BASE_URL` are legacy environment settings, not YAML.
- `config set KEY VALUE` updates one supported value atomically, preserving
  unrelated settings and comments. It can create missing mappings, but won't
  replace collections or block/multiline scalars. Use a single UTF-8 mapping
  up to 1 MiB. Avoid duplicate keys, aliases, anchors, tags, merge keys and
  directives. Existing files must be owned, regular, single-link and not
  writable by others. Writes are private (`0600`).

| Editable key | Value |
| --- | --- |
| `default_provider`, `providers.NAME.model`, `provider` or `model` under `ask`, `chat`, `exec` | ID: 1–256 ASCII letters, digits or `._-:/+@`, no leading `-` or `://`. `NAME`: 1–128 ASCII letters, digits, `_` or `-`. |
| `providers.NAME.on_refusal`, and its `cyber`, `policy`, or `default` entries | `off`, `false`, or a `provider[:model]` ID. Edit model-level rules directly in YAML. |
| `exec.suggestions` | 1–20 |
| `ask.max_turns`, `chat.max_turns` | 0–2147483647 |
| `sessions.enabled` | `true` or `false`; enabling alone doesn't opt into a database. |

Keys are case-sensitive. Use decimal integers without leading zeros. There
is no general credential editor. Embedding selectors and models can be read,
not set, through `config`.

`doctor --only config` checks **keys**, not values, credentials or connectivity.
It doesn't run deferred checks or apply fixes. Missing files are informational;
ordinary unknown keys warn and exit 0. Invalid YAML and strict violations exit
1. The checker accepts up to 64 levels and does not inspect sequence items.
Unknown MCP or server fields (even null), duplicate case-insensitive trimmed
header names and duplicate top-level MCP sections fail validation. Unknown
fields under `memory`, `memory.secrets` or global/provider `prompt_cache_keepalive`
fail when present: null and mappings containing only absent fields are absent;
`false`, `0`, quoted strings and empty lists count as present.

## Ask a question or use a pipe

```sh
printf 'passed: 84\nfailed: 16\n' | ./term-llm --config demo.yaml ask --porcelain 'What percentage passed?'
./term-llm --config demo.yaml ask -f report.txt:2-4 --timeout 45s --stats 'Summarize these lines.'
./term-llm --config demo.yaml ask --json 'Explain p95 in two sentences.'
```

- Repeat `-f` for literal UTF-8 files, up to 512 KiB total before slicing.
  Ranges are one-based inclusive (`:2-4`, `:2-`, `:-4`). Attaching a file does
  not grant a tool. Enabling `--tools read_file`, or naming an
  [agent that enables tools](agents.md#agent-tools-in-ask), can expose **other**
  workspace files too. Results go to the model; `--trace` also prints them on
  stderr. See [Agents and tools](agents.md) before granting access.
- Piped UTF-8 text up to `ask.stdin_inline_max_bytes` (default 10 KiB) is sent
  inline. Above it, the provider sees a path notice, not the contents. The
  private temporary file under `TMPDIR` or `/tmp` doesn't grant read access;
  normal exit removes it, a hard kill may not. `--inline-max-bytes 32KiB`
  overrides this threshold only. `ask.stdin_max_bytes` caps stdin at 20 MiB
  by default and at most. Both YAML settings are byte counts.
- For a fresh direct Ollama vision request, use `ask --no-session -f photo.png
  'Describe this image.'` or redirect the PNG to stdin. No ranges, staging,
  saved sessions or text retry. Keep PNGs within 512 KiB combined, 8192 pixels
  per axis and 16,777,216 pixels each; the JSON request must fit in 1 MiB.
- Interactive `ask` and command Info render streaming Markdown and highlight
  code using a vendored cmark parser and native layout. The renderer doesn't
  fetch links or execute code. `--text`, `--porcelain` and redirected output
  preserve raw Markdown. Plain output includes completed tool rows on stdout
  with fixed green/red status dots, even on pipes with `NO_COLOR`. Use
  `--porcelain` to omit the rows without losing intermediate assistant text.
  Successful nonempty plain output ends with a blank spacer line. Some
  Responses previews can still repeat their streamed prefix at completion.
  Check exit status even after seeing output: partial bytes can't be recalled.
- After a recognized [provider refusal](providers.md#hand-over-after-a-provider-refusal),
  `ask` ends with an error, or continues on the provider named by `on_refusal`.
  It reports the switch on stderr, or as an `attempt.discard` and a
  `model.switch` event with `--json`. The saved session keeps the new model, and
  `--resume` continues on it unless `-p` names another.
- `--json` emits newline-delimited events, including reported usage per call
  and final `stats` and `done`. `--stats` gives a non-JSON summary on stderr.
  Counts include tool rounds, not price estimates. No counts means unknown,
  not zero. Completed saved asks add measured counts to Go v87 sessions, not private
  v1/v2 stores. See [stored history](storage.md) for inspection and export.

## Chat in a terminal

Start `./term-llm --config demo.yaml chat --no-session` in a real terminal.
Enter sends; Ctrl+J, Alt+Enter, or Shift+Enter inserts a newline. Bracketed
paste leaves text in the draft; paste and draft are limited to 128 KiB each.
Type `/` for completions or Ctrl+P for the command palette. Tab fills the
selection; Enter runs it. Ctrl+/ or Ctrl+H opens the full, scrollable command
and keyboard reference. Exact names and aliases take precedence over unique
command prefixes. Unrecognized slash text, including absolute paths, is a
regular prompt. Opening the palette preserves an existing draft; commands
that would replace it must be typed separately.

`/model` or Ctrl+L opens model selection; Ctrl+R cycles reasoning effort,
Ctrl+S toggles web search, and Ctrl+T opens MCP. See the [provider guide](providers.md)
for route restrictions. Ctrl+O opens inspection; Ctrl+E toggles details. In
`/transcript`, use `/` to search, `n`/`N` to find matches, `r` for raw Markdown,
and `q` to leave. PageUp/PageDown scroll and Ctrl+Up/Ctrl+Down jump between prompts.

Typing `:shortcode` opens local emoji options. Typing `@model:` or `@m:`
offers locally known model references as plain text; choosing one does not
switch models. Native chat also offers permitted built-in `@agent:` names
where the typed delegation tool is enabled. Go's project-file and installed
agent mention index is not available. A popup selection never sends a turn.

A positive `--max-turns` overrides the configured turn budget. The last
attempt asks the model to finish without tools; already-admitted calls in
its response are still recorded. Use `--session-db PATH` instead of
`--no-session` for [saved history and branches](storage.md#chat-session-controls).

### Keyboard and approval differences

The Blood chat accepts legacy, xterm `modifyOtherKeys`, and Kitty key sequences,
including the Ctrl+/ and Ctrl+H help aliases. It restores the terminal's Kitty
keyboard flags and resets xterm `modifyOtherKeys` on exit and during `/shell` handoff.

During a reply, Help, Inspector, slash completion, copy, detail expansion, prompt
jumps, paging, and reasoning-effort selection remain local to the chat. Ctrl+L and
Ctrl+S are idle-only. Ctrl+K, Ctrl+N, and Ctrl+T retain their textarea meanings during
a reply. Ctrl+C copies a selected transcript before stopping work; otherwise it stops
a live reply or requires two presses to exit an idle chat. Esc dismisses the active
popup or selection before clearing an idle draft; while streaming it stops the reply
or rushes eligible queued guidance.

- **Approval:** Shift+Tab never grants yolo. It enables configured Guardian review or
  returns to prompt mode, and a live change waits for the active turn to settle. It
  never approves an already-presented request.
- **Sessions:** Ctrl+K and Ctrl+N refuse to replace a nonempty draft or discard queued
  guidance/unsaved work; submit an explicit session command after reviewing the draft
  instead.
- **Clipboard:** Idle Ctrl+V reads text from the local clipboard where available; the
  contents are treated as untrusted paste. While a reply streams, use your terminal's
  bracketed text paste. Live copy uses capped OSC 52 without starting another process;
  idle copy can also use native clipboard utilities. Clipboard image attachments and
  the image-selection strip are not implemented in native chat. A bracketed paste
  replaces a keyboard text selection rather than retaining the old selection over new
  text.
- The opt-in Go `TERM_LLM_CHAOS_MONKEY` shortcut is not implemented. It depends on
  Go's synthetic stream replay path, not ordinary chat cancellation.

### Stop, steering and unsent guidance

Enter during a reply accepts ordinary text as pending guidance. Up/Down select queued
items when the composer is empty, and Backspace/Delete explicitly remove the selected
item. When the current provider request can continue, guidance is incorporated in
acceptance order at the next response or tool boundary. Esc may rush accepted guidance
into a replacement provider request, preserving separately typed text; Ctrl+C and
exact `/stop` or `/cancel` stop instead. `/unsent` opens a local scrollable list;
`/unsent N` moves one entry to the composer, without sending it. A restored, recalled
or pasted line is not live consent for a capability change. With `--session-db`,
settled Stop guidance is recoverable after restart, including when no reply completed.
Without a store, it stays in the running chat process. Unsaved guidance accepted
during a live reply is still memory-only until it is parked; this is not crash
recovery for an active reply.

Blood's direct provider runner can rush only between provider polls, not while a
managed worker, Continuity turn or tool callback owns the session. In those cases Stop
keeps unconsumed guidance instead of starting another turn. Most commands that cannot
safely run live keep their text in the editor rather than reinterpreting it as
steering. Stored text guidance is recoverable through the same broker for legacy Blood
stores and the pinned Go schema. Go rows with unsupported rich attachments are listed
and retained instead of being partially restored. Explicitly stopped partial replies
remain visible in the current terminal but, unlike Go, incomplete exchanges are not
written to the normal session transcript or resent to the provider. Any recoverable
queued guidance is separate from that history.

Explicit `@agent:name` and `@agent:"name with spaces"` on the main chat and steering
paths require the typed, enabled `spawn_agent` capability and a permitted, resolvable
worker. The cue goes only on the current provider request; it does not grant
permission, change the active agent, launch a worker, or appear in the editor or
transcript. `TERM_LLM_AT_MENTIONS=0` or `false` disables the syntax. Blood's separate
legacy/scoped delegation hosts do not recognize these mentions yet. Streaming
validation is finalized at the request boundary: a rejected queued mention is
recoverable through `/unsent`. The built-in mention picker does not discover installed
agents or project files.

### Attachments, clipboard and shell

`/file [path|clear]` (`/f`) stages UTF-8 text locally, supports `~` and file globs,
and embeds staged text after the next authored prompt. With no argument it lists the
current files. The Blood port keeps its optional `:START-END` syntax when the exact
path doesn't exist, its 512 KiB aggregate limit, and its authored-only persisted
session text; it does not support the pinned Go chat's asynchronous audio/video
attachment preparation. The ordinary text read is synchronous, bounded, and rejects
non-regular files.

`/dirs [add|remove <path>]` uses Go's `term-llm/approved_dirs.json` under
`XDG_DATA_HOME` (default `~/.local/share`). The grants are canonical directory scopes
for chat attachments only, not model tools, delegated workspaces, or shell execution.
A root grant is refused even through a symlink. The port shows the resolved attachment
path and full proposed grant before accepting Enter or Tab, clears pre-buffered
terminal input before approval, and refuses pasted or queued changes. A clipped
preview cannot grant access. It fails closed on unreadable approval metadata; unlike
Go, updates are locked and atomic.

`/copy [N]` copies source Markdown; `N=1` is the latest completed reply. Unqualified
`/copy` or Ctrl+Y can copy live reply text. In the transcript, drag over rendered text
and copy it with Ctrl+C or Ctrl+Y. Idle copy uses the native clipboard with OSC 52
fallback (OSC 52 first over interactive SSH), capped at 100 KiB for OSC 52. While a
response is streaming, clipboard writes use bounded OSC 52 so a native clipboard
process cannot block the turn.

`/shell [--no-rc] [command ...]` (`/sh`) opens the local shell in the current session
directory, or executes the command exactly as authored. Chat relinquishes the terminal
while the shell is active and restores its input modes and display afterward. Blood
refuses pasted or queued shell invocations; it never sends `/shell` output to the
model. Go can also run a direct `!` command and send its result to the model. Blood
keeps a typed `!` draft local and directs you to `/shell` instead.

### Sharing, commits and reload

`/share [new] [raw] [noimages] [notools] [public|unlisted|private]` shares only a
saved session. The native port accepts Go's `share.provider: command` and
`share.command` argv settings (resolved from the launch config), with the same helper
request, private `index.html`/`session.md` bundle, visibility and update/new choices.
Confirm the selection yourself; Escape or Cancel publishes nothing. A short terminal
must be enlarged before it can confirm a share. Unlisted links are not private, and
replacing one does not remove the old link. On updates, prior exclusions are kept.
Native bundles contain redacted saved dialogue and attempted tool names, never
image/audio bytes or raw tool payloads. `notools` omits even the names. Raw reasoning
is not saved in the native transcript; `/share raw` checks the Go configuration gates
and refuses when there is no exportable raw reasoning. The built-in GitHub provider is
not implemented in the port; sharing requires an explicit command helper. Only
configure a helper you trust with the selected transcript.

`/commit [intent]` reviews the session checkout, offers staged-only, everything or
literal whole-file selection, and opens a separate editable message. Ctrl+S commits,
Ctrl+F goes back to file scopes, Ctrl+R regenerates the local draft, and Escape
cancels. Unlike Go, the native command asks before staging even when the index is
empty, and uses manual scope selection and a local draft instead of sending Git diffs
to a planning or message agent. It bypasses Git hooks/signing and stops when a merge,
rebase or similar operation is in progress. Cancelling does not create a commit;
staging previously confirmed remains. A changed HEAD or staged patch must be reviewed
again before committing.

`/reload` refreshes the public model catalogue and display configuration of an idle
chat. The existing session, history, draft, queue, opened provider route, launch
prompt and grants stay in place. Invalid configuration leaves them untouched. Go can
also re-exec a new binary; the native command does not attempt a process handoff.
Restart from the shell to apply launch-only settings or run a new binary. Pasted or
queued invocations are not treated as consent for these actions.

### Worktrees

`/worktree` (`/wt`) supports `new`, `browse`, `switch`, `root`, `pwd`, `diff`,
`promote`, and `rm` (`remove`). Creation moves staged, unstaged and untracked changes
from root unless `--clean` is given. Dirty removal requires `--force` or a separate
force confirmation in the browser. Promotion stages a snapshot in the root checkout
without committing or pushing; `--branch` keeps the original worktree and places its
dirty changes on a new branch in root. If you decline assisted recovery after a
conflicting promotion, the root checkout is reset and the source remains intact.

- Worktree bindings drive `/shell`, local file-tool paths, and OSC 7, without changing
  the process working directory or expanding existing protected-path policy. Blood
  does not rebuild the active agent's prompt and skill/MCP roster on a bind. On cold
  resume it only restores saved checkouts of the repository selected at launch.
  Sessions using Blood's older explicit SQLite layout are treated as in-use until
  their worktree binding is cleared; that layout lacks Go's active/archived status.
- Blood requires fresh physical input for browser confirmations and assisted recovery.
  Pasted or queued commands cannot mutate worktrees. Changing a worktree is also
  refused while delegated work is active or while continuity has the workspace pinned.
- Blood runs bounded Git operations locally and does not automatically initialize or
  fetch submodules, invoke Git hooks or filesystem monitor commands, or honor
  inherited Git directory/index overrides. An explicitly configured
  `TERM_LLM_WORKTREE_SETUP` is supported. These operations run in the foreground
  rather than as asynchronous Bubble Tea tasks. Name completion uses a local catalog
  refreshed at launch and on binding/browser changes.

## Preview a shell command

```sh
./term-llm --config demo.yaml exec --print-only --auto-pick 'Count lines in report.txt'
```

`--print-only` never executes; **do not pipe the result to a shell**. Omit
`--auto-pick` for the selector. Use arrows or `j`/`k`; `i` asks the same model
to explain a suggestion without tools. `q`, Esc or Enter closes Info. The last
row accepts a refinement. A dumb terminal uses a numbered chooser instead.

Without `--print-only`, **Enter on a command runs it immediately** using
`/bin/sh` with your permissions, not in a sandbox. The numbered chooser asks
for confirmation. Noninteractive execution requires both `--auto-pick` and
`TERM_LLM_ALLOW_AUTORUN=1`; leave the variable unset. `-p` selects a provider,
not preview mode. Use a model that supports tool calls. Literal `-f` text and
piped input share a 512 KiB budget including framing. For reviewed file changes
use [coordinated edits](agents.md#review-direct-file-edits) instead.

## Manage MCP connections

`mcp path`, `list`, `status`, `add` and `remove` operate on
`$XDG_CONFIG_HOME/term-llm/mcp.json` (default `~/.config/term-llm/mcp.json`),
not the file selected with `--config`. In a disposable configuration try
`./term-llm mcp add demo -- /bin/echo hello`, `./term-llm mcp status demo` and
`./term-llm mcp remove demo`. This registers and removes a command without
launching it. `add` also accepts an HTTP(S) URL without userinfo; its host and
first path segment can appear in the name. Static status doesn't check OAuth.

`mcp info NAME` **connects**. Use only trusted stdio commands or Streamable HTTP
servers: stdio starts the process before tool approval. In `ask` or `chat`,
`--strict-mcp-config --mcp-config PATH --mcp NAME` confines selection to the
supplied catalog. The provider sees tool schemas and results. Review requested
arguments; Esc denies a prompt. Explicit `mcp run SERVER TOOL key=value`
calls the tool **without confirmation**.

In `chat`, `/mcp` or Ctrl+T opens a filterable server picker; Enter toggles its
highlighted server and Escape closes it without discarding the chat draft. `/mcp list`
shows bundled presets, `/mcp start|stop|restart NAME` changes the live selection, and
`/mcp status tools` lists tool names. Tool calls still need individual approval.
Starting a configured server is a trust decision: stdio servers run with your
account's permissions. Unlike Go, `/mcp add NAME` shows the exact command/endpoint and
requires fresh confirmation before registering and enabling a preset. Pasted and
deferred commands cannot change MCP state.

Overlay definitions remain tied to their launch; strict mode ignores the global
catalog and disallows `/mcp add`. Unlike Go, supplying an overlay alone does not start
its processes: select a server with `--mcp`, the picker, or `/mcp start`. Live
selection is not restored from the saved transcript as a launch grant. Blood's
connection handshake is synchronous and cancellable, and status shows the connected
catalog rather than Go's discovery diagnostics. `/mcp login` and `/mcp logout` explain
that the Blood transport has no browser OAuth or token store; they do not open a
browser or alter credentials.

## Repeat a request or report usage

- `./term-llm --config demo.yaml loop --done-file done.txt:COMPLETE --max 2 'Assess {{state.txt}}'`
  checks a local marker before sending. An external process must update it.
  Use an explicit Ollama HTTP IPv4 loopback **origin** with port (no `/v1`
  suffix), or select a configured native text provider with an applicable
  `on_refusal` rule. After a handover, subsequent iterations use the replacement.
  Each attempt rereads named files and sends their contents, not the
  predicate. Use regular files without symlinks or hard links below the working directory on the
  same mount; 512 KiB per file and rendered prompt. `--history N` carries up to
  64 summaries in memory. There are no tools or persistent sessions. The
  direct Ollama route does not use credentials or a proxy.
  Failures count toward `--max` (default 10); marker and limit both exit 0,
  so inspect the reason on stderr.
- `./term-llm usage -p term-llm --since 20260101 --until 20260131 --json` reads
  recorded JSONL under `$XDG_DATA_HOME/term-llm/usage` (default data root
  `~/.local/share`). Dates are inclusive local days; the default is seven local
  calendar days including today. `-p` selects the log source. Only recorded
  positive costs are summed. Unpriced rows retain their tokens; use
  `--include-external` for externally tracked entries. No live quota queries.

## Embed text or transcribe audio locally

These commands require separate trusted servers on numeric IPv4 loopback HTTP
addresses with explicit ports. They don't use a proxy, expand credentials or
fall back to a cloud provider. Merge these sections into your own YAML without
duplicating mapping keys:

```yaml
embed:
  provider: local
  providers:
    local:
      type: openai_compatible
      base_url: http://127.0.0.1:8080/v1
      model: my-embedding-model
transcription:
  provider: local
providers:
  local_whisper:
    base_url: http://127.0.0.1:8081
```

```sh
./term-llm --config demo.yaml embed --format array first second
./term-llm --config demo.yaml embed --similarity -f a.txt -f b.txt -o score.txt
./term-llm --config demo.yaml transcribe recording.wav --language en --porcelain
```

Embeddings batch arguments, literal files, then trimmed nonblank stdin. JSON
is the default; `array` emits one vector per line. Similarity compares two
inputs or ranks the others against the first by cosine score. `-o` creates a
private file without overwriting. Limit: 128 inputs, 512 KiB UTF-8 total and
1 MiB each for request and response. Use `-p NAME[:MODEL]` to override selection.

Transcription sends one nonempty regular file up to 8 MiB to whisper.cpp
`/inference`. A named `openai_compatible` provider with a literal `api_key`
can use `/audio/transcriptions` instead. `url` takes precedence over `base_url`.
`--provider` and `--model` override the defaults. The result is text without
timestamps; no device recording. Limit: 1 MiB response within 10 seconds.

## Generate or edit an image

Use a [trusted delegated proxy](providers.md) that selects `chatgpt`: either list
it in `proxy.providers` or omit that list to select every provider. Set `image.provider: chatgpt` and, if needed, the nested
`image.chatgpt.model` independently of the text model. For an HTTPS proxy,
a `proxy.token` reference such as `file:///absolute/path/to/token` requires
the standard user-owned config and a private user-owned regular token file;
no symlinks or expansion. No direct OAuth or other image provider fallback. Requests may incur charges.

```sh
./term-llm image --no-clipboard 'A red sailboat at sunset'
./term-llm image -i boat.png 'Make it a linocut' -o print.png
```

The default directory is `~/Pictures/term-llm/` or `image.output_dir`.
Explicit `-o PATH` can replace a regular file. `-o -` writes only image bytes.
Use `--no-display` and `--no-clipboard` to suppress interactive previews and
copying. A still is PNG; edit one local PNG, JPEG or WebP up to 20 MiB, or use
`-i -` with an explicit prompt. `--gif` generates 2–16 frames without input,
size or aspect ratio. A timeout or interruption doesn't cancel remote work;
check the outcome before submitting again.

## Shell completion

```sh
term-llm config completion fish             # print the script
term-llm config completion zsh --install    # write it and show the setup step
```

Bash, zsh, fish and PowerShell are supported. `--install` writes to
`~/.bash_completion.d`, `zsh/site-functions` under `$XDG_DATA_HOME`, or the fish
or PowerShell completions directory under `$XDG_CONFIG_HOME`. The scripts ask the
binary for commands, flags and values, so they also offer your own providers,
models, agents, skills, MCP servers, config keys, jobs and memory fragments.
`mcp run` offers the tools saved by the last `mcp info` or `mcp run`. Job names
need a running jobs server; completion waits at most half a second for it.

Some choices differ from Go until the port catches up:

- Model names come only from the config and the built-in lists. Go also refreshes
  and reads saved live lists, so it can offer more models for providers such as
  Ollama, OpenCode Go, Copilot and Antigravity, and speed variants for ChatGPT.
- Providers routed through a credential proxy are treated as ordinary ones, and
  models or embedding and classification providers granted only by the proxy are missing.
- At most 64 models per provider are offered.
- Agent and skill names are offered without a config file. Go requires its setup
  wizard to have run.

## Command tree coverage

The CLI parses public invocations before loading configuration, opening stores,
reading stdin, or starting an application. Use `term-llm help COMMAND [SUBCOMMAND]`
for the registered syntax. Put a literal value that starts with `-` after `--`
when it is an operand; for a flag value use `--name=value` or give the flag its
next argument. Optional `--resume` values require `=` (`--resume=#42` or `-r=#42`).
Only Go's Tier 1 common flags are normalized before a command. Usage errors
print `Error: …` without the help page. The tree does not replace application
safety checks or change which operations require approval.

| Command or area | Go surface not registered in Blood |
| --- | --- |
| Root | `agy-login`, `audio`, `auth`, `benchmark`, `contain`, `debug-log`, `extensions`, `lifecycle`, `live`, `music`, `notify`, `pprof`, `proxy` (native client connector), `service`, `setup`, `upgrade`, `video`; `--debug-raw`, `--cpuprofile`, `--memprofile`, `--pprof`. |
| `ask`, `chat` | All Go flags are registered (`--debug`, `--read-dir`, `--write-dir`, `--shell-allow`, `--allow-project-skill-tools`, `--fast`, `--user`, `--session-origin`, `--persistent`, `--progressive`, `--stop-when`, `--continue-with`, `--auto-send`, `--text`). Ask `--persistent`, `--progressive`, and `--allow-project-skill-tools` fail closed until those engines/script tools are ported. Protected system folders (such as `/etc`, `/proc`, `/sys`) remain refused by Blood's workspace policy under `--read-dir`/`--write-dir`. When deferred MCP tool discovery is active, Blood refuses calls to unloaded deferred MCP tools until they are loaded through `tool_search` (whereas Go executes them directly). |
| `exec`, `edit`, `loop` | Flags are registered; local tool/MCP/search execution loops are not yet wired into `exec`/`edit`/`loop` (non-empty tool/MCP/search flags and `exec --approval`/`--auto`/`--yolo` fail closed). On a terminal, `edit --yolo` still shows the diff and asks `Apply? (Y/n/i)` (matching Go, where `--yolo` only covers tool approval); without a terminal, Blood previews and writes nothing with or without `--yolo`. |
| `swarm` | `--read-dir`, `--write-dir`: local directory tools are unavailable. |
| `image` and `models` | Image: `--operation`, `--edit-model`, `--width`, `--height`, `--steps`, `--cfg-scale`, `--negative-prompt`, `--safe-mode`, `--scale`, `--enhance`, `--enhance-prompt`, `--enhance-creativity`, `--replication`. Models: `--type`. |
| `serve` | `hub`, `mcp`, and the `telegram` platform. Web/API flags not registered: `--identity-header`, `--identity-name-header`, `--identity-email-header`, `--public-url`, `--disable-location-sharing`, `--cors-origin`, `--session-ttl`, `--session-max`, `--setup`, `--telegram-carryover-chars`, `--jobs-server`, `--jobs-workers`, `--verbose`, `--tool-map`, `--suppress-server-tool-calls`, `--enable-widgets`, `--disable-widgets`, `--widgets-dir`, `--extensions`, `--extensions-dir`, `--disable-extensions`, `--csp`, `--enable-file-tracking`, `--hub-url`, `--hub-node-id`, `--hub-node-name`, `--hub-connect`, `--hub-register`, `--hub-registration-token`, `--passkey-auth-file`, `--passkey-bootstrap-token-file`, `--passkey-recovery-token-file`, `--print-passkey-bootstrap-token`, `--passkey-trusted-proxy`, `--passkey-session-idle`, `--passkey-session-max-age`, `--debug`, `--mcp`, `--max-turns`, `--tools`, `--write-dir`, `--shell-allow`, `--system-message`, `--allow-project-skill-tools`. |
| `serve proxy` | `--debug-payload-dir`, `--debug-payload-max-bytes`, `--debug-payload-max-total-bytes`, `--passkey-bootstrap-token-file`, `--passkey-recovery-token-file`, `--public-url`. |
| `config`, `skills` | Skills: `browse`, `update`, `add`. `skills.include_ecosystem_paths` is `false` by default; Go defaults to `true`. When it is `true`, `skills new`, `copy`, `path`, `edit`, `validate`, `--local` and `--source` read the `claude`, `codex`, `gemini` and `cursor` folders, but plain `skills`, `skills show`, `ask` and `chat` refuse to run. |
| `sessions`, `mcp` | Sessions: `share`, `browse`, and `export gist`; `sessions list` (including `--status` and `--tag`) uses Blood's compact single-line format rather than Go's wide header table; `sessions delete` cleans the default `agy-safe` store, not proxy-registered native agy roots (`proxyclient.RegisteredAgyNativeRoots`). MCP: `browse`, `login`, `logout`, upstream OAuth `status`, and registry resolution in `add`. |
| `memory` | `mine --insights` (fails before calling a provider). |
| `usage`, `doctor`, `classify`, `process` | All `usage` flags are registered and validated (live external APIs remain unavailable without an HTTPS client). `classify` supports TypeSafe System One (direct and proxied); `classify models` and OpenAI/Cloudflare backends fail closed. `process list` validates local Linux procfs records and cleans stale entries; `process restart`/`restart-all` fail closed without `pidfd`. |

Blood-only compatibility entries are intentionally hidden: root `--config`
and `db` (and its `init`, `check`, `migrate` routes); `config show` and
`config example`; `ask --trace` and `--no-spinner`; `chat --prompt` (`-q`),
`--timeout`, and `--no-spinner`; `exec --no-spinner`; `image --internal-tool-result`;
`serve --platform`; `mcp status` (local configured names, **not** OAuth grants);
and `--json` on memory fragment/insight commands that lack a Go JSON flag.
Private fixture and worker launch routes are not part of the public tree.
The Jobs bearer token still defaults from the environment at runtime; unlike
the Go declaration, help does not publish that environment-supplied secret.

Help descriptions retain upstream text, so they can describe capabilities the
Blood application does not yet implement: ask/editor attachment globs and
clipboard, progressive runs, some chat controls, named loop agents, swarm
manifest actions, additional media routes, skill ecosystems, serve platforms,
passkeys and endpoint parity, session metadata and export fields, vector memory
and external usage sources, and doctor scopes other than `config`. Examples that
require an omitted command/flag were dropped. See the related guides for the
working application subsets. The ask, chat, serve, and serve-proxy applications
still receive argv after tree validation; their internal parsers remain to be
converted. Native agent-run worker argument and descriptor contracts are unchanged.
