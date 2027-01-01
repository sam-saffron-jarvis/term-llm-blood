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
  not grant a tool. Enabling `--tools read_file` can expose **other** workspace
  files too. Results go to the model; `--trace` also prints them on stderr.
  See [Agents and tools](agents.md) before granting access.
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
  fetch links or execute code. Use `--text`, `--porcelain` or pipes for plain
  output, `NO_COLOR=1` for no colour and `--no-spinner` to hide progress.
  Check exit status even after seeing output: partial bytes can't be recalled.
- `--json` emits newline-delimited events, including reported usage per call
  and final `stats` and `done`. `--stats` gives a non-JSON summary on stderr.
  Counts include tool rounds, not price estimates. No counts means unknown,
  not zero. Completed saved asks add measured counts to Go v87 sessions, not private
  v1/v2 stores. See [stored history](storage.md) for inspection and export.

## Chat in a terminal

Start `./term-llm --config demo.yaml chat --no-session` in a real terminal.
Enter sends; Ctrl+J or Alt+Enter inserts a newline. Bracketed paste leaves text
in the draft. Paste and draft are each limited to 128 KiB. Up/Down navigate
rows and then recall. Tab completes slash commands. Ctrl+P opens the palette;
Ctrl+H shows help. `/model` displays the current selection; see the
[provider guide](providers.md) before switching.

Ctrl+O opens the inspector, Ctrl+E toggles tool details. In `/transcript`, use
`/` to search, `n`/`N` to move, `r` for raw text and `q` to leave. During a
reply Esc or Ctrl+C cancels locally and keeps your next draft. The remote
request may still finish. Check effects before trying again.

`/export PATH` writes a new Markdown transcript, not a tool trace. `/new` or
`/clear` resets the conversation and cells; `/quit` exits. For persistence use
`--session-db PATH` instead of `--no-session`. See [sessions and recovery](storage.md).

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
arguments; Esc denies a prompt. Ctrl+T shows active tools in chat. Explicit
`mcp run SERVER TOOL key=value` calls the tool **without confirmation**. No
registry installation, OAuth setup or MCP bridge into JavaScript cells.

## Repeat a request or report usage

- `./term-llm --config demo.yaml loop --done-file done.txt:COMPLETE --max 2 'Assess {{state.txt}}'`
  checks a local marker before sending. An external process must update it.
  Use an explicit Ollama HTTP IPv4 loopback **origin** with port (no `/v1`
  suffix). Each attempt rereads named files and sends their contents, not the
  predicate. Use regular files without symlinks or hard links below the working directory on the
  same mount; 512 KiB per file and rendered prompt. `--history N` carries up to
  64 summaries in memory. No tools, credentials, proxy or persistent session.
  Failures count toward `--max` (default 10); marker and limit both exit 0,
  so inspect the reason on stderr.
- `./term-llm usage -p term-llm --since 20260101 --until 20260131 --json` reads
  recorded JSONL under `$XDG_DATA_HOME/term-llm/usage` (default data root
  `~/.local/share`). Dates are inclusive UTC; the default is seven local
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

Use a [trusted delegated proxy](providers.md) with `chatgpt` explicitly in
`proxy.providers`. Set `image.provider: chatgpt` and, if needed, the nested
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
