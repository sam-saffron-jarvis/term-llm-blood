# Local web, jobs, and notifications

The Web UI, headless API, Jobs API, and static credential proxy bind only to `127.0.0.1`. They do not install a service. Use a private configuration and disposable home, XDG directories, and workspace when trying examples. A Web or Jobs bearer token controls access to the listener; it is not consent for an agent tool call. Keep tokens out of URLs, prompts, and logs. See [Database maintenance](storage.md) for offline copies and migration.

[Browser chat](#open-a-browser-chat) · [Recovery](#reconnect-stop-or-recover) · [Workers](#delegate-from-a-browser-chat) · [Jobs](#schedule-or-inspect-a-job) · [Headless and voice](#serve-headless-text-or-a-voice-page) · [Proxy](#run-a-static-credential-proxy)

## Open a browser chat

Set `TERM_LLM_SERVE_TOKEN` privately; the server does not generate a token. With a configured text provider, run `term-llm serve web` and open `http://127.0.0.1:8080/ui/`. Enter the bearer in **Server token**. The provider and model are selected at startup; `--provider NAME[:MODEL]` overrides that selection. Plain Web chat is text-only. Use `--no-auth` only for trusted local use; it is not available with installed agents or Jobs. The embedded frontend comes from Go term-llm at `f3e656eb6` ([notices](../licenses/WEB-NOTICES.md)); this listener does not require a Go server.

For a local Chat Completions peer at port `19001`, the following Go-format configuration also works for the named-agent and headless examples. Point `TERM_LLM_CONFIG` at its private absolute path. This example assumes the peer already serves the two named models; the tests provide synthetic peers, with no model accounts needed.

```yaml
provider_discovery: config
default_provider: ollama
providers:
  ollama:
    type: openai_compatible
    model: parent-model
    allowed_models: [parent-model, worker-model]
    base_url: http://127.0.0.1:19001/v1
skills:
  enabled: false
sessions:
  enabled: true
```

The embedded pages are the same as Go's, but this server does not implement everything they can show. Not available yet: **Settings → Providers** (`/admin/providers`) and signing in to providers from the browser, and the web shell. Projects can be enabled with `--projects` or `serve.projects.enabled: true` (advertising `projects.enabled: true` in `/v1/capabilities`), registered/ordered/browsed through `/v1/projects`, `/v1/projects/order`, and `/v1/project-directories`, and bound to chats on `/v1/responses`, skills, and `@` mentions. Managed worktree mutations (create with uncommitted migration, delete, merge, and promote) hold a non-blocking flock on `term-llm-worktree-mutation.lock` inside the repository's `.git` common directory and leave that lock file in place afterwards; unlike Go's in-process lock, Blood also refuses a concurrent worktree mutation from another `term-llm` server process targeting the same repository. A provider's `display_name` is used in the model picker, as in Go.

### Work in a folder with an installed agent

Install the profile under `$XDG_CONFIG_HOME/term-llm/agents/workspace-reader/` (default `~/.config/term-llm/agents/workspace-reader/`). Selecting another config file does not move the registry. Use an exact installed name, not a path, built-in, or repository profile. This example uses the configured numeric IPv4 HTTP loopback `ollama` route. An installed Web agent can also use a configured native text route with an applicable `on_refusal` rule; its browser approvals and workspace scope are unchanged.

`workspace-reader/agent.yaml`:

```yaml
name: workspace-reader
provider: ollama
model: parent-model
allowed_models: [ollama:parent-model, ollama:worker-model]
tools:
  enabled: [read_file]
```

Optionally add `system.md` beside the manifest. From the dedicated workspace, with the executable on `PATH`, run:

```sh
term-llm serve web --base-path /chat --auth bearer --agent workspace-reader \
  --approval prompt --read-dir "$(pwd -P)"
```

The agent works in the folder you start the server from. Keep that folder separate from the private store. `--read-dir` is optional and, if given, must be that folder's canonical absolute path. Open `http://127.0.0.1:8080/chat/`, connect, and ask the agent to read `observation.txt` (create it with non-sensitive content first).

The profile can enable `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `shell`, `web_search` and `read_url` (via `--search`, `agent.yaml` `search: true`, or explicit tool allowlists; disabled by `--no-search`), skills (`activate_skill`, `search_skills`, `/v1/skills`, and `/v1/sessions/<id>/skills/invoke` for `main` execution; isolated skills with `context: fork` are refused; skills with `allowed-tools` restrict offered and callable tools for that turn), MCP servers (configured in `mcp.json`, selected via `agent.yaml` `mcp:` or `/v1/sessions/:id/mcp`), and (for built-in and per-session agents) managed child agents (`spawn_agent`, `wait_agent`, `continue_agent`, `cancel_agent`, `list_agents`), with the same tool code and checks as `ask`. A child that asks for approval after its chat's reply has ended waits, and the request appears in that chat's next turn that uses a child agent tool (Go denies it at once). File tools stay inside the folder. A shell command does not: it runs as you and can reach anything you can. Do not combine installed-agent Web mode with `api` or `jobs`.

Choose who approves actions with `--approval`:

| Mode | What happens |
| --- | --- |
| `auto` (default) | Guardian reviews writes, edits and shell commands. Reads run without asking. If Guardian is not available, the browser asks instead. |
| `prompt` | The browser asks about every action, except shell commands the profile's allow list matches. |
| `yolo` | Nothing is reviewed. |

`--auto` and `--yolo` are short forms. `serve.approval_mode` and `approval.default_mode` in the config set the default.

**Approve** allows only the displayed operation once. **Deny** skips the operation and returns a denial result; it does not stop the answer. Tool results go to the selected model and may contribute to saved context. Neither a login, an attachment, nor a previous decision authorizes another call.

A response fails if the model takes longer than `--response-timeout` (default 30 minutes, or `serve.response_timeout`) to complete a reply. Each completed reply restarts the clock, and waiting for your decision pauses it. While a shell command runs, the server continues answering state and reload requests, and **Stop** or `--response-timeout` terminates the command's process group immediately.

### Attach text or images

In the installed-agent chat, use **Add → Upload file**, wait for the chips to finish uploading, then send a message. Attachments are limited to four nonempty UTF-8 text files without NULs or decoded PNGs (up to 2,048 × 2,048), at most 65,536 bytes each. The full encoded provider request, including history and tools, must fit within 1 MiB. If it is too large, remove a file, shorten the prompt, or start a new chat. A filename is a display label, not a path to read.

Upload sends bytes to the local server; submitting the message sends them to the configured model. The server holds up to 32 uploads (2 MiB raw) in memory. Unused uploads expire after 10 minutes; after admission they belong to that session and can supply historical context for up to 60 minutes or until server exit. Admitted references cannot be submitted again even if the response fails. Reselect the original if appropriate. Saved history can retain names, types, and quotations, not the original bytes or previews. A continuation requiring missing attachment data fails before contacting the model; start a fresh chat and reattach if needed. Cancellation or removing a chip cannot retract data already sent.

### Reconnect, stop, or recover

Reload the same chat URL (`/chat/chat/N` with the example mount) to reattach to an in-flight answer or pending decision. Do not resubmit the prompt. **Stop** targets the foreground answer. If an approval modal blocks **Stop**, do not approve just to dismiss it. Use an HTTP client with `Authorization: Bearer <token>` on each request, under the configured mount:

1. `GET /v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1&selected_session=N` resolves the page number to `selected_session.id`.
2. `GET /v1/sessions/{sid}/state` returns `active_response_id`. `GET /v1/responses/{rid}` returns status and a checkpoint; `GET /v1/responses/{rid}/events?after=N` replays events after the given sequence, then follows live. On a replay `409`, fetch a fresh checkpoint.
3. To stop instead of reattaching, `POST /v1/responses/{rid}/cancel` with an empty body or `{}` (or `POST /v1/sessions/{sid}/stop` with `expected_response_id` and `expected_run_epoch`). This prevents dispatch of an undecided operation; it cannot undo an operation already performed.
4. While a turn is running, `POST /v1/sessions/{sid}/steering` (or `/interrupt`) queues guidance to inject at the next tool or reply boundary (`DELETE /v1/sessions/{sid}/steering/{id}` cancels before delivery; `/stop` or `/cancel` via `/interrupt` stops the turn). Unconsumed queued guidance is parked as `unsent_steering` in `/state` on Stop, failure, or server restart and can be fetched or discarded via `GET`/`DELETE /v1/sessions/{sid}/steering/unsent/{id}`.

A configured Web Responses refusal handover writes the input, model-switch marker
and new session identity before sending to the replacement. A user-requested model
switch on an existing session commits the switch and new session model as soon as
the target's first reply or tool call is saved; failures or cancellations after that
point end only the turn, while earlier failures keep the previous model. A client
reconnecting to a running listener can replay the switch and gets the current
model from its checkpoint. A stored switch survives a target failure or
cancellation. The replacement does not inherit granted approvals.

Replay and pending decisions live only in memory. Finished replay expires after 60 seconds and retains up to eight responses. Successful turns are saved in the shared Go v87 session store, normally `$XDG_DATA_HOME/term-llm/sessions.db` (default `~/.local/share/term-llm/sessions.db`, overridable via `sessions.path`); `sessions.enabled: false` keeps history only in memory. Reopen saved agent chats with the same installed profile and physical workspace. Restart does not resume unfinished responses, replay tool effects, restore grants, or recover an initial turn that never saved. Screening saved tool history is not a guarantee of redaction.

## Delegate from a browser chat

Install `workspace-worker/agent.yaml` and give it a nonblank `system.md`, for example `Use only the approved reader and report the requested result.` The parent and worker both use the loopback route configured above.

```yaml
name: workspace-worker
provider: ollama
model: worker-model
allowed_models: [ollama:worker-model]
max_turns: 4
workspace: none
tools:
  enabled: [read_file]
```

Add the following `spawn` policy to the parent manifest, replacing its `tools.enabled` list with `[read_file, spawn_agent]` for a foreground worker or `[read_file, queue_agent, wait_for_jobs]` for detached work. Either path requires explicit tool opt-in, an exact worker allowlist, and positive depth and concurrency. Existing model and tool allowlists and preferences still apply. The model cannot choose a different working directory or provider. Use the same listener command as above; detached work additionally requires persistent Web sessions, not `serve web jobs`.

```yaml
spawn:
  allowed_agents: [workspace-worker]
  max_parallel: 1
  max_depth: 1
  timeout: 20
  agent_models:
    workspace-worker: ollama:worker-model
```

### Get a worker result in this answer

Ask: “Use `spawn_agent` to have `workspace-worker` read `observation.txt` and report the result.” Approve the exact worker, model, task, and root, then separately decide each child read. Launch consent is not read consent. The child sees its installed instructions and the delegated task, not the parent history or attachment bytes; the task itself can quote material the parent has seen. The child can use only readers common to the parent and worker within the pinned root. Expand the worker tool row to see progress. Reload to reconnect, or stop the parent to stop the foreground worker. The worker is bounded to 30 seconds or the shorter configured limit, within the parent deadline. Its answer is returned to the same tool round, subject to the history privacy screen; there is no separate child chat or worker resume after restart.

### Queue a worker and get a completion notice

Ask: “Use `queue_agent` to have `workspace-worker` read `observation.txt`. Set `notify_when_done: true` and return the run ID without waiting.” Review **two** one-time decisions: permission to launch the named worker and permission for `read_file` in the displayed physical root. The second decision authorizes bounded reads within that root, **not** just the file named in the task. There are no per-file prompts after admission. Refuse either decision if the scope is too broad. The worker does not inherit parent approvals or attachments.

- Save the `run_id` (`run_…`) and the original chat URL. The receipt confirms admission, not that a read happened, the worker started, or the work succeeded. The parent can answer again while the run is active. Reloading or stopping the parent does not cancel an admitted worker.
- Refresh the original chat once the run is terminal. If requested, one durable completion card reports terminal status and run ID, not the raw worker answer. It is not a push notification, external delivery, model turn, or permission grant. No notification is sent by default, and the standalone CLI has no `notify` command.
- In that same chat ask: “Use `wait_for_jobs` with `run_ids: ["<run ID>"]` and report the stored status and response. Do not queue another job.” This lookup accepts up to eight distinct owned IDs, waits up to five seconds, and never starts work or extends its deadline. Check the same ID later if still active. A missing card does not establish that work failed or did not run.

There is one delegation attempt per parent response, no recursion, and no arbitrary job lookup. Both worker calls require a nonblank task of at most 4,096 UTF-8 bytes. If supplied, `model` must match the exact qualified selection and, for `queue_agent` only, `cwd` must match the pinned root. Detached workers get at most 30 seconds (less if configured or requested), eight provider requests, eight read attempts and a 16 KiB answer. Hidden paths, traversal, links, special files and nested mount crossings are rejected by the native detached reader. The private scheduler runs one worker at a time, with at most 64 unfinished assignments per store and 64 subscriptions per chat. Its `web-jobs-*.sqlite3` store retains assignments, results, and notice metadata separately from the Web transcript and manual jobs. Reopen with the same profile, config, workspace and stores. Interrupted work is marked failed rather than resumed on restart. Admission and saving the parent turn are separate: a missing parent answer is not evidence that nothing ran.

## Schedule or inspect a job

Run `term-llm serve jobs --port 19002 --auth bearer` with a private `TERM_LLM_SERVE_TOKEN`. In a separate client shell, set `TERM_LLM_JOBS_SERVER=http://127.0.0.1:19002` and `TERM_LLM_JOBS_TOKEN` to the same token. Jobs alone defaults to the root; if using `--base-path`, append its value to the client URL. Plain `serve web jobs` shares the bearer at `/ui` by default. This is the v2 Jobs API, not a Jobs browser console. **Anyone holding its bearer can submit program jobs with the server user's OS permissions.** Loopback is not a sandbox. Use a separate token from chat and do not share it as a read-only credential.

Try a manual program job without a model:

```sh
term-llm jobs create --data '{"name":"hello","runner_type":"program","runner_config":{"command":"/usr/bin/printf","args":["hello\n"]},"trigger_type":"manual","trigger_config":{}}'
term-llm jobs trigger hello --json
term-llm jobs runs hello --limit 10 --json
```

Programs use an absolute executable path and direct argv, not a shell option. Inspect `stdout` and `stderr` on the run (up to 64 KiB per stream). To run the installed `workspace-worker` from the previous example instead, save a named-agent definition as `job.yaml`, substituting the same real path in both places. The workspace must be physically separate from the server working directory, home, config, and private store. Keep configuration and stores unreadable through the workspace.

```yaml
name: read-observation
enabled: true
runner_type: llm
runner_config:
  agent_name: workspace-worker
  instructions: Read observation.txt and report its contents.
  cwd: /absolute/path/to/workspace
  provider: ollama
  model: worker-model
  read_dir: [/absolute/path/to/workspace]
  tools: read_file
  max_turns: 4
  persist_session: false
trigger_type: manual
trigger_config: {}
timeout_seconds: 20
```

```sh
term-llm jobs create --file job.yaml --json
term-llm jobs trigger read-observation --json
term-llm jobs active --json
term-llm jobs run events "$RUN_ID" --limit 200 --offset 0 --json
term-llm jobs run get "$RUN_ID" --json
```

Set `RUN_ID` from the trigger's `id` field (`run_…`, not `job_…`). A trigger queues work without waiting. Check `status` and `exit_reason`; a successful named-agent result is in `response`. Tool start/end events report progress without raw arguments or read contents. To stop work, use `jobs run cancel "$RUN_ID"`; `jobs pause <name>` only stops future scheduling. The client's `--timeout` bounds individual HTTP calls, not the job. If a mutation loses its response, inspect state before retrying.

- **Once:** use `trigger_type: once` and `trigger_config: {run_at: "<future RFC3339 timestamp>"}`. Leave the definition enabled for the scheduler; it is disabled after firing. Use `jobs list --all` to include completed once jobs.
- **Recurring:** use `trigger_type: cron` and `trigger_config: {expression: "0 0 1 1 *", timezone: UTC}`. Check `next_run_at` with `jobs get`. A manual `jobs trigger` is separate and does not advance the five-field cron schedule.
- **Restart:** keep the same configuration and data directories. Inspect `jobs runs`, `jobs run get` and `jobs run events` for terminal state. Interrupted in-flight attempts are marked terminal, not resumed or retried. Queued manual Jobs API runs that never started are retained and may still run. There is one worker and no overlapping run of the same job.

Named Jobs require the exact installed name, literal nonblank `system.md` and instructions, explicit matching `read_dir`, `tools: read_file`, `workspace: none` in the installed profile, and explicit `persist_session: false`. `max_turns` must be 1–8. The runner rechecks profile/model policy at dispatch. The loopback `ollama` route still denies credential, header, endpoint, or proxy overrides. A standalone named job may use a configured native text route that has an applicable `on_refusal` rule; the independent read-only workspace grant does not change. Browser-queued jobs remain pinned to their approved local endpoint. The submitted read scope supplies the sole workspace grant, with no interactive approval or additional roots. It cannot enable shell, writes, skills, delegation, arbitrary environment, or notifications. The native reader rejects hidden paths, traversal, links, special files and nested mount crossings. The runner caps instructions at 32 KiB and answers at 16 KiB. There is also a separate unnamed text-only runner. It defaults to Ollama; an explicit configured provider can use its handover rule. The shared Go v2 jobs database at `$XDG_DATA_HOME/term-llm/jobs_v2.db` (default under `~/.local/share`) retains definitions, events, and results even without a chat session.

## Serve headless text or a voice page

Run `term-llm serve api --port 9090 --base-path /` with the configured numeric loopback `ollama` route and a private `TERM_LLM_SERVE_TOKEN`. An operator-selected native text route with an applicable `on_refusal` rule is also supported. A client cannot select a different route. This has no browser UI or session history. `GET` and `HEAD /healthz` are public; authenticated `GET /v1/models` and `GET /v1/providers` expose configured metadata even if inference is unavailable. `POST /v1/chat/completions` accepts JSON with `system`, `user`, and `assistant` text messages and at least one user message. Set `"stream":true` for SSE, or omit it for JSON. Omit `model` to use the startup model. For example, on a trusted local shell with the private token already set:

```sh
curl -fsS http://127.0.0.1:9090/v1/chat/completions \
  -H "Authorization: Bearer $TERM_LLM_SERVE_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"Say hello."}]}'
```

This route uses the YAML startup configuration and does not fall back when the route is unsupported. It has no tools, attachments, or credential forwarding from HTTP clients. Only the server-selected configuration can authorize a provider or its proxy. It allows 64 messages, 128 KiB decoded message text, and a 256 KiB reply, with a ten-second upstream deadline. Plain `serve web` also exposes these endpoints under its mount, but its displayed catalog describes Web Responses and can differ from the headless startup selection.

For experimental **voice-only WebRTC**, use bearer-authenticated plain `serve web` (not combined with `jobs`) and open `/ui/live` or `/live` under your custom mount. Use a supported text provider and a private `live` section with `enabled: true`, `provider: openai`, and `openai` settings such as `model: gpt-realtime`, `voice: marin`, and a server-side literal `api_key`. The optional base URL must use HTTPS or explicit loopback HTTP for testing. Enter the **Web token**, not the provider key, in the browser. Starting a call can send microphone audio and incur provider charges. Camera and screen sharing (`live.video`) are not available. Captions stay on the page; there is no recording store, history binding, tools, reconnect, or WebSocket control. Closing the peer and dropping the local slot are not provider shutdown acknowledgement. The supported JSON and multipart signaling paths have been exercised with synthetic peers, not cloud services. See `tests/parity/voice_demo.py` for the loopback browser demo (Python Playwright, Chromium, espeak-ng, and ffmpeg). The embedded voice page is built by `python3 scripts/generate/voice_page.py` after editing its sources; ordinary builds use the checked-in asset.

## Run a static credential proxy

`serve proxy` is a separate local server. It accepts scoped caller bearers and supplies a different, file-backed upstream bearer per route. This is not a managed-account proxy. Use a private admin token file (at least 32 non-whitespace characters), separate upstream key files (each `0600`), and a private state directory (`0700`, or a new directory in a private parent). Example operator YAML for a synthetic upstream on port `19001`:

```yaml
providers:
  openai: {label: Local}
secrets:
  upstream: {file: /absolute/path/to/upstream-key}
routes:
  - name: local
    provider: openai
    profile: openai
    usage: auto
    local_prefix: /local/
    upstream: http://127.0.0.1:19001/v1
    allow_insecure_http: true
    enabled: true
    caller_auth: {header: Authorization, prefix: "Bearer "}
    set_headers:
      Authorization: {secret: upstream, prefix: "Bearer "}
    allow: ["GET =/models", "POST =/chat/completions"]
```

```sh
term-llm serve proxy --auth bearer --admin-token-file ./admin-token \
  --state-dir ./proxy-state --config ./operator.yaml --port 8082
# From a second terminal:
term-llm serve proxy health --port 8082
```

Using the **admin** bearer, read `GET /_proxy/api/state`, then `POST /_proxy/api/callers` with `name`, the current `revision`, and `providers` (as a list of IDs) or explicit route `grants`. Save the returned caller token securely; it is shown only at creation. Use the **caller** token for `GET /_proxy/client/v2/providers` and the permitted mounted routes. Edit grants or `provider_changes` with admin `PUT /_proxy/api/callers` at the current revision; revoke with admin `DELETE /_proxy/api/callers` and JSON `{"id":"<caller id>"}`. Admin `GET /_proxy/api/requests` and `/requests/export` under that prefix expose bounded request metadata. `usage: auto` enables bounded sampling of supported numeric usage; a missing measurement is not a zero-cost guarantee. The state file is `proxy.db` in the private state directory (Go v17 WAL schema; older Go v1–v16 proxy stores migrate automatically on startup). Restart to load a changed operator configuration and reissue grants invalidated by the change.

The default native HTTP/1.1 proxy verifies HTTPS upstreams with system TLS. Unencrypted upstreams require `allow_insecure_http` and numeric IPv4 loopback. Supported route methods are GET, HEAD, POST, PUT, PATCH, and DELETE with exact or descendant allow rules. Responses can include JSON, SSE and binary data. There are no redirects, WebSockets, MCP bridge, passkeys, spend enforcement, or automatic retry or fallback after a transfer failure. `TERM_PROXY_NATIVE=1` explicitly restricts the native path to loopback HTTP; `TERM_PROXY_SHARDS=1`, `2`, `4` or `8` explicitly selects the legacy transport instead. Do not combine the selectors. The proxy idle timeout is not an overall request deadline. See [Providers](providers.md) for configuring a delegated client, rather than operating this service.

#### Refusal handover for approved clients

Put [refusal handover](providers.md#hand-over-after-a-provider-refusal) settings
under `providers.<id>.client` for the source inference provider in operator YAML:

```yaml
on_refusal:
  cyber: off
  default: backup:approved-model
models:
  - id: sensitive-model
    on_refusal: off
```

Use the target's exact proxy provider ID. A bare provider ID selects its default
model. Each model can replace the provider rule entirely; omit its `on_refusal`
to inherit, or set it to `off` (or `false`) to disable handover.

The target must be an inference provider on the **same proxy**, already granted
to the client and selected for proxy use. This rule adds no grants and does not
use local vendor credentials. An unavailable target is `off` for that entry;
it does not fall through to `default` or a lower-priority block. Local rules
can override discovered rules. Structured Responses refusals are relayed to the
client; unrelated upstream error bodies remain redacted.

**The target receives the conversation, including earlier tool results.** Only
route to providers you trust with that data. Once a switch is recorded, a target
failure does not switch the session back.

Port gaps: the static proxy shows normalized rules in authenticated admin state;
it does not yet have Go's managed-provider **Client config** editor, validation
preview, grant warnings, or operator-config export. Client-side discovery uses
the native scoped inference and ChatGPT Responses transports. Unlike Go’s
load-time discovery, the port takes the rules from the inference catalog;
SDK-only and other specialized transports do not yet supply that snapshot.
The port’s `config show` remains a credential-free projection, and `config set`
can edit supported scalars but not whole model entries or collections.


## Verify locally

From the project root, run executable tests with the **absolute** candidate path. For example, the following exercise the stateless API, Web reconnection, scheduled runs, and the static proxy with private synthetic loopback peers:

```sh
BIN="$PWD/term-llm"
python3 -B tests/serve/test_completions_journey.py "$BIN"
python3 -B tests/serve/test_replay_journey.py "$BIN"
python3 -B tests/jobs/test_named_agent_journey.py "$BIN"
python3 -B tests/proxy/test_default_native.py "$BIN"
```

The browser tests for read approvals, attachments, foreground delegation, and detached notices additionally need Python Playwright and system Chromium. They use the embedded frontend and disposable profiles and stores. From the project root, pass the same absolute executable to `tests/serve/test_web_agent_browser.py`, `tests/serve/test_web_uploads_browser.py`, `tests/serve/test_web_delegation_browser.py`, or `tests/jobs/test_queue_agent_browser.py`. Do not point these tests at a live home, profile, or model.

### Provider handover parity limits

- Web replay is process-local; an in-flight Go-style continuation is not
  restored across listener restarts. The committed switch remains in the
  transcript and the next turn starts on the saved provider and model. The
  Blood Web and managed-child projections do not split billed usage by provider
  across the switch as Go does.
- Blood's narrow Web `spawn_agent` is a synchronous, ephemeral, local-reader
  worker. It does not have Go Web's durable child lifecycle or cross-provider
  child routes. The managed CLI child lifecycle is separate.
- Browser-queued named jobs are still pinned to their existing Ollama Chat
  Completions surface, which does not emit the Go structured refusal errors.
  Go's progressive jobs, Web goals and manual model-swap orchestration,
  Telegram, Live text/control runs, and the Anthropic compatibility endpoint
  are not available in this host.
