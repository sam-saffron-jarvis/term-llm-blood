# Providers and transports

This guide covers outbound text inference and model listing on Linux x86-64. The Blood CLI uses the existing Go YAML. **A provider name selects a configuration and authorization scope; its `type` selects the protocol.** A named profile does not inherit the canonical profile's mount, model, or allowlist. See [native routes](#native-text-routes) and [when the SDK is needed](#what-runs-at-the-sdk-boundary).

## Select and inspect a provider

```sh
./term-llm providers --builtin
./term-llm providers --configured
./term-llm providers NAME --json
./term-llm models -p NAME --json
./term-llm models -p NAME --stale
./term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p NAME:MODEL 'Check the stream'
```

Replace `NAME` and `MODEL` with a configured provider key and model. Set `CONFIG` to the absolute path of your private YAML file. `models` takes a provider name, not a model selector. `-p NAME[:MODEL]` selects the provider at startup for `ask`, `chat`, `exec`, or `edit` where supported, overriding defaults within applicable provider and agent policy.

An unsupported `/model NAME:MODEL` switch leaves the earlier selection in
place. Select named Zen and OpenCode Go routes in a new chat. Switching does
not change existing approvals or the Guardian; cross-provider switching is
unavailable with child-capable local tools, into ChatGPT, or into SDK-only
routes.

`providers` reports registry metadata, not login or connectivity. `models --stale` reads local configuration only, not a cached remote catalog. Use ordinary `models -p NAME` for a live lookup where supported; `--refresh` is not a portable way to force one and is rejected on several named routes. Native listings report IDs, not reliable prices, limits, or a promise that a model has a native inference route. Scoped listings apply local and discovered restrictions. Some lists include configured choices that were not returned live. Listing a model grants neither inference nor tool access.

### Hand over after a provider refusal

`on_refusal` is opt-in. It lets another provider or model answer when the first
provider explicitly blocks a request. **The target receives the conversation,
including earlier tool results**, not just the latest prompt. Only configure a
target you trust with that data. Its normal billing and policies apply.

```yaml
providers:
  chatgpt:
    on_refusal:
      cyber: claude-bin:opus-max
      policy: off
      default: anthropic:claude-sonnet-4-6
    models:
      - id: gpt-6.3-astra
        on_refusal: off
```

- `cyber` matches a Responses `cyber_policy` error or an Anthropic refusal with
  the `cyber` category. `policy` matches a Responses `invalid_prompt` only when
  the provider says it flagged the prompt. An ordinary invalid request, an
  authentication error, or a model writing "I can't help" doesn't trigger a switch.
- `default` handles recognized refusals without an entry of their own.
  `on_refusal: provider:model` sets just `default`; a provider alone selects its
  default model. `off` or `false` turns off the block or one entry, and a
  matching `off` does not fall back to `default`.
- The first defined block wins: **local model → local provider → discovered model →
  discovered provider**. Blocks never merge. Omit the model’s `on_refusal` to
  inherit; set it to `off` to suppress handover. With no matching rule in the
  winning block, the original error is shown.
- The [credential proxy](automation.md#refusal-handover-for-approved-clients)
  advertises handover settings only to clients that negotiate `on-refusal`.
  A discovered rule can only use inference through the same proxy with an
  existing grant, never a direct provider or local credentials. An unavailable
  discovered target acts as `off` for that entry; it does not try `default` or
  a lower-priority block, or prevent configuration from loading.
- The target must be enabled and pass its own `allowed_models`. It may be outside
  the agent's `allowed_models`.

Only the refused request is sent again. Completed tool results are kept, and
unfinished text from that attempt is dropped. Nothing switches if the refused
attempt already made a tool call, and there is at most one switch per run. If the
target can't be opened, the session stays on the original model. Otherwise the
session stays on the target until you change it, even if the target also refuses.

In native interactive chat, a successful switch appears in the transcript and
inspector; the saved route is used by a later turn or a cold resume. Side questions,
compaction requests and `/swarm` launches do not hand over. Blood's compaction
is local, and persistent chat turns are not implemented. The native chat's
launch-pinned advanced delegation runtime does not participate in handover.

A recognized refusal also skips ChatGPT's authentication and backoff retries.

The engine-backed `ask`, managed child, `exec`, `loop`, Web Responses and
named-job paths can use the rule on their supported routes. The stateless Chat
Completions endpoint can also use it; it holds retractable text until the
attempt succeeds so a client never sees it attributed to the replacement.
Direct `edit` uses the provider's stream instead of the engine, as in Go, and
does not hand over. OpenAI-compatible refusal text is not a structured refusal.

### Model and information controls in chat

- `/model [provider:model-or-alias]` and Ctrl+L use a searchable picker that leaves
  the draft intact. The Blood picker uses configured providers/model aliases and the
  authenticated ChatGPT model list; it does not probe other providers in the
  background or maintain Go's cross-process model recency history. ChatGPT metadata is
  read on demand from the opened proxy mount, not from a local login or alternate
  endpoint. Existing launch-only route and model policy checks still apply. The saved
  session’s provider/model advances after a successful reply rather than on selection
  alone.
- `/effort [value]` and Ctrl+R use configured and supported static effort levels.
  During a reply they defer an admitted change to the following provider request and
  keep the current reply and draft. Blood does not refresh every provider’s dynamic
  effort catalog. `/pro` is limited to supported public OpenAI GPT-5.6 models, but its
  setting is not persisted in the session database.
- `/fast` and `/ultrafast` apply at the next provider request; ChatGPT requires an
  advertised speed tier from its authenticated catalog. An uncached metadata lookup
  waits until the active reply releases its transport. `/ultrafast` is hidden from
  suggestions if not advertised; typing it explicitly still shows the
  provider-specific explanation.
- `/search` and Ctrl+S change search for later requests. Blood keeps explicit
  `--no-search`, installed-profile ceilings, and existing continuity/delegation
  restrictions. Pasted or queued commands cannot enable search. Search selection is
  not restored from database rows and does not add tools to an existing protected
  capability envelope.

- `/stats` opens the **Chat Stats** dialog. It reports active context, retained
  history, fresh/provider input and output as received, cache counts, and visible
  turn/tool activity. Blood uses its existing context estimate when the provider does
  not supply a total. This dialog does not carry Go's pricing, request-by-request
  provider/guardian accounting, compaction pressure grid or tool-discovery
  diagnostics.
- `/usage` is distinct from local token accounting. Providers without a live-usage
  facility receive the same kind of error as Go. Blood's TUI does not yet connect to
  the separately authorized ChatGPT account endpoint or the OpenCode Go and Grok
  account endpoints. No account request or credential fallback is attempted.
- `/cache [auto|5m|1h]` controls cache breakpoints on the native Anthropic chat route;
  it starts short and auto upgrades after a long pause. Blood keeps the choice for the
  current open conversation only, not in Go's saved cache state. `/cache stats`
  reports that this chat does not run cache keepalives; there is no keepalive
  scheduler or saved cost report.
- `/thinking` cycles collapsed → expanded → off → collapsed, supports `status` and
  `raw`, and recognizes its `/reasoning` alias. The raw mode requires `reasoning.raw`,
  a chat-specific override, or `TERM_LLM_SHOW_RAW_REASONING`. Click a rendered header
  to expand or collapse just that block, including an active stream. The Ctrl+R
  reasoning-effort binding is separate: it changes provider effort, not visibility.
  Ctrl+E only changes tool details. Blood displays a single retained reasoning block
  per finished visible reply; it does not reconstruct Go's ordered reasoning/tool
  segments or rehydrate reasoning from saved transcripts. Status titles and bodies
  pass through the terminal cleaner; wire-only reasoning replay is not copied to the
  display or exported.
- `/inspect` retains Blood's transcript, system-prompt and metadata inspector. It does
  not yet render Go's tool-discovery catalogue and keepalive history. `/system` uses
  Go's argument folding, shows short notices or a scrollable dialog, and changes
  subsequent requests in the current conversation only. Blood preserves its appended
  capability limits and still requires turning operational continuity off before
  changing the prompt.
- `/user` names future displayed user turns, not previous turns or provider messages.
  The current implementation does not populate the Go author directory or stamp queued
  messages until Blood admits them to the request stream.
- `/persistent` requires an explicit typed command; abbreviated, pasted and queued
  invocations do not confer consent. On other models/routes it reports the pinned
  model restriction. Blood cannot yet start the 24-hour Astra work on the eligible
  routes because the persistent request deadline and clock support are not
  implemented. It never substitutes an ordinary request.

## Native text routes

| Provider | Direct inference | Inference through an authorized v2 proxy | Model listing |
| --- | --- | --- | --- |
| Ollama | Native Ollama; eligible named chat switches use Chat Completions. | Not part of the delegated HTTP adapters below. | Native direct. |
| OpenAI, Anthropic, Gemini | Responses, Messages, and Gemini streaming respectively. | Same protocols on the canonical profiles; named `type: openai` also supports Responses. | Native direct and on these delegated profiles. |
| OpenRouter, xAI, Venice, NEAR AI, SambaNova, Obscurify, vLLM, `openai_compatible` | Chat Completions; Venice needs a configured relay. | Chat Completions on the canonical profiles or an exact named `openai_compatible` binding. | Native direct and scoped. |
| ChatGPT | No direct native OAuth. | Native HTTP Responses. | Native scoped; direct OAuth listing may need the SDK. |
| OpenCode Zen (`zen`) | Chat Completions, canonical or eligible named custom base. | Chat Completions, canonical or eligible named profile. | Native live on those bindings; Big Pickle and `-free` IDs are hidden, not denied for inference. |
| OpenCode Go (`opencode-go`) | Canonical pinned Chat Completions, Responses, Messages, and Gemini; also catalog-resolved custom bases (see below). | Canonical pinned and eligible catalog-resolved routes; named profiles use scoped catalog resolution for eligible pinned and unpinned IDs. | Native live on eligible canonical and named bindings. |
| Grok, Copilot | Direct subscription routes use the SDK. | Canonical or explicitly typed named profiles. Grok uses Responses; plain IDs skip the inference catalog lookup, while supported effort variants use it. Copilot selects Chat Completions or Responses from the scoped catalog and applies advertised efforts. | Native scoped. |
| Bedrock | Direct AWS access uses the SDK. | Eligible Bedrock OpenAI Responses and Anthropic Messages; Messages accepts SSE and AWS binary EventStream. The proxy handles AWS authentication. | Local metadata, not a live Bedrock inventory. |
| Antigravity (`agy-bin`) | Native ACP with the official `agy` executable. | Native ACP with an existing Go Antigravity proxy. | Local metadata only, as for other CLI companions. |
| Claude Code (`claude-bin`) | Native, with the official `claude` executable. | Native, with a Go proxy that shares a Claude subscription. | Local metadata only, as for other CLI companions. |

ChatGPT requests follow Go: system text is sent as `developer` input items, and every turn asks for reasoning summaries and encrypted reasoning with `store: false`. Unlike Go, this port does not replay the encrypted reasoning items, either on tool follow-up rounds or in later turns, so the model does not carry its earlier reasoning forward.

### Configure an endpoint

For custom names use 1–64 lowercase ASCII letters, digits, `_` or `-`, starting with a letter. Avoid reserved provider and proxy names, `-bin` endings and YAML booleans or nulls. Set `type` explicitly. Use private, user-owned configuration files (`0600`).

A direct `base_url` is the API root, not the operation URL. For local Ollama text, use a trusted loopback or private IPv4 HTTP address with port. It does not provide TLS, DNS or authentication.

For registry HTTP adapters, use HTTPS or plain HTTP on numeric loopback for offline fixtures, without user info, queries or fragments. Standard compatible routes can also accept an exact `url`; native Zen and OpenCode Go custom-base routes use `base_url`. Use `ZEN_API_KEY` or `OPENCODE_API_KEY` for the corresponding direct provider when a supported literal `api_key` is unset.

Named direct Zen and OpenCode Go require an explicit custom base outside `opencode.ai` and its subdomains and no active global or provider-local proxy binding. Zen normalizes `bigpickle`, `big_pickle` and `big pickle` to `big-pickle`. Use `big-pickle` in restricted profiles. A final lower-case `-minimal`, `-low`, `-medium`, `-high`, `-xhigh` or `-max` can select effort separately from the wire ID.

`account`, which selects a separate `chatgpt`, `copilot` or `grok` login in Go, has no effect here: those providers only run through a delegated proxy, which owns the login. As in Go, it is an error on any other provider, and the name may only use lowercase letters, digits, `-` and `_`.

### Delegate to a proxy

`proxy.url` is the proxy root, not the mount or operation URL. The client fetches `GET /_proxy/client/v2/providers`, selects the exact configured name and a compatible advertised inference mount, and uses the scoped caller bearer for requests on that mount. Put the exact key, not its type, in `proxy.providers` for a named binding. An omitted `proxy.providers` list can delegate all providers; an empty list disables delegation. Respect `proxy.direct` exceptions.

The proxy route does not forward the direct provider's key or custom inference headers. Use only the credential forms supported by your adapter. Some scoped HTTP and OpenCode Go routes accept a private absolute `file:///` token reference in the standard user config over HTTPS. Where supported, `proxy.tag` appends attribution once to an untagged proxy-issued caller token (`sk-tlp-` followed by 64 lowercase hexadecimal digits); it does not grant access. For native tagged routes, use a 1–64 character ASCII label starting with a letter and containing letters, digits, `.`, `_`, or `-`; avoid YAML-ambiguous labels such as `on` or `true`.

For example, an existing proxy that advertises the exact provider key `team-zen` can use this configuration shape (replace the placeholders with your authorized binding and model):

```yaml
provider_discovery: config
default_provider: team-zen
providers:
  team-zen:
    type: zen
    model: "MODEL_ID"
    allowed_models: ["MODEL_ID"]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [team-zen]
```

Nonempty `allowed_models` lists are exact and case-sensitive. Authorize both the requested selector and any different resolved wire ID wherever policy applies. A scalar `models` list is metadata, not an allowlist or a model mapping. An eligible Bedrock request can use a supported full ID or a simple `model_map` alias for it. Use a full OpenAI ID such as `global.openai.MODEL` on `<mount>/openai/v1/responses`; exact aliases take precedence over splitting effort suffixes. Anthropic Messages also accepts supported inference-profile ARNs and streams through `/model/<escaped-id>/invoke-with-response-stream` on the mount. Do not change proxy selection, strip required settings, or relax an allowlist to force a native transport.

### Long answers and refused requests on ChatGPT

As in Go, a ChatGPT answer has no total deadline or total stream size limit unless you set `--timeout`, which is then exact. The request fails if no response headers arrive within 2 minutes, or if nothing at all arrives for 5 minutes. Single events, decoded text and non-streaming JSON bodies are limited to 8 MiB.

An unsuccessful POST can be retried as in Go, unless it reports a recognized
[provider refusal](#hand-over-after-a-provider-refusal):

- `401` and `403`: once more, immediately. A proxy that has just refreshed its upstream credential accepts the same delegated token.
- `408`, `425`, `429` and `5xx`: for up to 30 minutes, waiting for `Retry-After` (or the ChatGPT reset time on a `429`), or else backing off from 1 to 30 seconds. `ask` and `chat` show each wait; Ctrl-C, Esc and `--timeout` still end it. A wait beyond the window fails at once and names it.

Nothing is sent again after a `200` response has started. Error messages report the status and reset time but never the provider's error text. Requests carry `originator: term-llm`, a `proxy-` account ID derived as in Go, and a `session_id` used for prompt-cache routing.

Differences from Go:

- Connection failures, silent streams and error events inside a `200` stream are reported, not retried.
- `session_id` is random per `term-llm` process, not the saved session's ID, so resumed conversations start with a new cache route.
- `User-Agent` is `term-llm/blood` and `X-Term-LLM-Proxy-App` is `term-llm-blood`, so proxy logs can tell this client from Go's.
- Discovery does not send `X-Term-LLM-Proxy-Capabilities`: this client only reads the ChatGPT route, not the extra entries those capabilities request.
- The other native adapters still limit a whole response to 120 seconds without `--timeout`.

### How OpenCode Go resolves models

- Canonical pinned selectors use the reviewed rules in `src/internal/llm/providers/responsesproviders/opencodego/rules.blood`. A compatible endpoint must speak the pinned protocol. New versions and unsupported effort variants in reserved model families are not automatically pinned.
- On eligible direct custom bases, the catalog-resolved adapter reads the bound `/models` as availability only. A literal match wins over effort-suffix parsing. With a valid catalog response, an unlisted eligible ID can still proceed under local policy. The `muse-spark-` and `gemini-` prefixes choose Responses and Gemini respectively; ordinary IDs use Chat Completions. Named direct profiles use this resolver rather than the canonical pin table.
- Catalog-resolved delegation reads scoped `<mount>/models` for availability and separate OpenCode public metadata for protocol, effort and limits. The public request carries no bearer, user prompt, or tool results; the metadata cannot authorize a model or redirect inference. A literal scoped ID wins; an effort variant requires an available base and advertised effort. A failed lookup is terminal, not permission to guess a protocol. Live listing on a named delegate also reads scoped availability. Optional public metadata adds effort and deprecation hints, and the list may display eligible configured choices. Neither hints nor configured choices establish availability or prime inference.

To refresh the checked-in pin rules deliberately, use `python3 scripts/generate/opencode_rules.py /path/to/api.json` with a reviewed local catalog, then inspect and test the change. This is not part of a normal build or model lookup.

## What runs at the SDK boundary

The optional `term-llm-provider-sdk` is a **matching regular executable beside the actual Blood binary**, not a `PATH` lookup or a replacement Go CLI. The main executable selects the route and retains the conversation, tool execution, and approval decisions. For SDK inference or listing, it starts one adapter process per request and passes the selected provider and original configuration snapshot over private stdin, not in the arguments. The adapter calls pinned Go provider libraries and returns provider events or model IDs. Use a trusted install directory and trusted config; see [build instructions](../CONTRIBUTING.md#build). No Go compiler is needed at runtime.

An otherwise supported configuration can select the SDK **before native provider I/O**. Common examples are direct Grok or Copilot subscription inference, direct Bedrock, unported model variants or protocols, and route-specific advanced options such as `srv://`, reference-backed credentials, model mappings, `fast`, service tiers, WebSockets, or Responses server-state continuation. Support for these options depends on the route; installing the sibling neither validates an invalid configuration nor grants access. The scoped Grok CLI uses an experimental, explicit `-p` SDK route without tools or direct-login fallback. Cursor and Vibe are catalog-only here.

**Inference and listing can differ.** For example, these file references are not interchangeable with literal tokens:

| Configuration | Inference | Listing |
| --- | --- | --- |
| Direct `openai_compatible` or Zen with a file-backed `api_key` | Requires the SDK. | A live lookup can fail even with the SDK. |
| Named `openai` or `zen` over a proxy with a file-backed `proxy.token` | Requires the SDK. | Requires the SDK. |

Direct `openai_compatible` inference with a file-backed custom header also requires the SDK. Keep file references private; a successful lookup does not make an untrusted endpoint safe.

**Model shortcuts are route-specific.** For direct `openai_compatible` inference, a selector such as `fast` or a structured `models` alias can be sent literally instead of resolving as it would in Go. A configured per-model effort or token limit may not reach the wire. Installing the SDK does not fix an already-native selection. Do not rely on these settings to enforce a budget. Never widen an allowlist to get an alias through.

**Do not invoke the SDK as a dry run.** Its Go configuration loader can resolve credentials and perform proxy discovery before sending inference. An SDK listing can consult configured or cached entries as well as the network. A missing helper can therefore explain a failure before HTTP, but is not proof that installing it would succeed. The CLI does not follow a sibling symlink, provide a login flow or try a different account.

Once native discovery, lookup, or inference starts, a failure, denial, or cancellation does not launch the SDK, retry, switch mount or protocol, or fall back to a direct account. An approved tool follow-up is a new request, not a retry. The one exception is a ChatGPT POST refused by its HTTP status, [described above](#long-answers-and-refused-requests-on-chatgpt). Some routes rediscover the binding for each tool round, while others retain it for one turn. Failed or incomplete tool proposals do not grant permission to execute anything.

Startup text routes also serve eligible `exec --print-only` suggestions, `edit --dry-run` previews and ordinary Web Responses (`POST /ui/v1/responses`). Applying an edit still requires approval. A Web request cannot rebind the server's startup selection or grant tools. Outbound Chat Completions is separate from the server's inbound `/ui/v1/chat/completions` and installed web-agent routes. Foreground transport support does not expand Guardian review, nested workers, swarm, or attached steering; see [Agents and approvals](agents.md).

## Use Claude Code in ask or chat

Install the official `claude` on a trusted `PATH`, sign in with it once, and select `claude-bin:MODEL`, for example `term-llm chat -p claude-bin:opus-high`. The model is a Claude Code alias or a full model ID, and `-low`, `-medium`, `-high`, `-xhigh` or `-max` sets the effort. Agent defaults can select `claude-bin` for `ask` and `chat`; `edit` requires explicit `-p`, and `exec` is not supported.

Claude Code runs with its own tools, hooks, memory and settings files switched off. It reaches the tools you enabled through a private loopback MCP server, and each call goes through term-llm's normal approval before anything runs. One `claude` process serves a whole user turn: it waits while you approve a call and then receives the result. A later message in the same chat continues Claude Code's saved session.

These `providers.claude-bin` settings apply:

| Setting | Effect |
| --- | --- |
| `thinking_summaries: false` | Do not request thinking summaries. Older versions of Claude Code need this. |
| `enable_hooks: true` | Let Claude Code run its own hooks. Hooks are outside term-llm's approvals. |
| `env: {NAME: value}` | Extra variables for the child. `$NAME` and `${NAME}` are expanded. The isolation and proxy variables cannot be overridden. |
| `proxy: {url, token}` | A proxy route for this provider only. |

With a global or provider proxy, Claude Code connects only through that proxy, with a separate configuration directory under the cache directory. If the route is missing, refused or invalid, the request fails; it never uses your personal Claude login.

Differences from Go:

- Opening a saved chat in a new process replays the conversation as text instead of resuming Claude Code's session.
- If Claude Code rejects `--thinking-display`, the request fails and names the setting above. Go retries without the flag.
- A replayed conversation that is too long fails. Go shortens old tool results and tries again.
- Images in replayed older messages become a placeholder. Images in the new message are sent.
- A proxy without a shared login returns an error. Go starts an operator sign-in.
- Inherited `NO_PROXY` entries are replaced, not merged, when a proxy is used.
- `TERM_LLM_CLI_WIRE_TRACE` is refused.
- Claude Code is not a Guardian reviewer or a nested worker route.

## Use Antigravity in ask or chat

Install the official `agy` on a trusted `PATH` and make Git available for its neutral working directory. Select `agy-bin:MODEL` at startup. For direct use, set up the personal safe-mode login with the Go CLI's `agy-login`. For delegated use, choose `agy-bin` on the existing Go v2 proxy with supported vault metadata and a scoped certificate; Blood's static-credential proxy does not host shared Antigravity accounts. Delegated failures never try the personal login. Agent defaults can select `agy-bin` for `ask` and `chat`; `edit` requires explicit `-p`, and `exec` is not supported.

Blood negotiates ACP and checks the advertised model and effort. Each tool round stops at the first registered proposal, then starts a fresh ACP request with replayed text and the approved result or denial. There is no persistent ACP conversation, concurrent tool batch or native Antigravity shell. Prompts over 150,000 bytes are rejected. Delegated calls use a temporary home; the neutral directory and restricted profile are not an OS sandbox. Antigravity is not a nested worker route or a Guardian reviewer.
