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

At an idle chat prompt, `/model` shows the current choice; `/model NAME:MODEL` can switch between eligible native routes. An unsupported switch leaves the old selection in place. Select named Zen and OpenCode Go routes in a new chat, not via `/model`. A saved session records a successful cross-provider change on the next saved turn, not at selection. Resume does not restore the route. Switching does not change the Guardian reviewer or existing approvals; cross-provider switching is unavailable with child-capable local tools, into ChatGPT, or into SDK-only routes.

`providers` reports registry metadata, not login or connectivity. `models --stale` reads local configuration only, not a cached remote catalog. Use ordinary `models -p NAME` for a live lookup where supported; `--refresh` is not a portable way to force one and is rejected on several named routes. Native listings report IDs, not reliable prices, limits, or a promise that a model has a native inference route. Scoped listings apply local and discovered restrictions. Some lists include configured choices that were not returned live. Listing a model grants neither inference nor tool access.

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

### Configure an endpoint

For custom names use 1–64 lowercase ASCII letters, digits, `_` or `-`, starting with a letter. Avoid reserved provider and proxy names, `-bin` endings and YAML booleans or nulls. Set `type` explicitly. Use private, user-owned configuration files (`0600`).

A direct `base_url` is the API root, not the operation URL. For local Ollama text, use a trusted loopback or private IPv4 HTTP address with port. It does not provide TLS, DNS or authentication.

For registry HTTP adapters, use HTTPS or plain HTTP on numeric loopback for offline fixtures, without user info, queries or fragments. Standard compatible routes can also accept an exact `url`; native Zen and OpenCode Go custom-base routes use `base_url`. Use `ZEN_API_KEY` or `OPENCODE_API_KEY` for the corresponding direct provider when a supported literal `api_key` is unset.

Named direct Zen and OpenCode Go require an explicit custom base outside `opencode.ai` and its subdomains and no active global or provider-local proxy binding. Zen normalizes `bigpickle`, `big_pickle` and `big pickle` to `big-pickle`. Use `big-pickle` in restricted profiles. A final lower-case `-minimal`, `-low`, `-medium`, `-high`, `-xhigh` or `-max` can select effort separately from the wire ID.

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

### How OpenCode Go resolves models

- Canonical pinned selectors use the reviewed rules in `src/internal/llm/providers/responsesproviders/opencodego/rules.blood`. A compatible endpoint must speak the pinned protocol. New versions and unsupported effort variants in reserved model families are not automatically pinned.
- On eligible direct custom bases, the catalog-resolved adapter reads the bound `/models` as availability only. A literal match wins over effort-suffix parsing. With a valid catalog response, an unlisted eligible ID can still proceed under local policy. The `muse-spark-` and `gemini-` prefixes choose Responses and Gemini respectively; ordinary IDs use Chat Completions. Named direct profiles use this resolver rather than the canonical pin table.
- Catalog-resolved delegation reads scoped `<mount>/models` for availability and separate OpenCode public metadata for protocol, effort and limits. The public request carries no bearer, user prompt, or tool results; the metadata cannot authorize a model or redirect inference. A literal scoped ID wins; an effort variant requires an available base and advertised effort. A failed lookup is terminal, not permission to guess a protocol. Live listing on a named delegate also reads scoped availability. Optional public metadata adds effort and deprecation hints, and the list may display eligible configured choices. Neither hints nor configured choices establish availability or prime inference.

To refresh the checked-in pin rules deliberately, use `python3 scripts/generate/opencode_rules.py /path/to/api.json` with a reviewed local catalog, then inspect and test the change. This is not part of a normal build or model lookup.

## What runs at the SDK boundary

The optional `term-llm-provider-sdk` is a **matching regular executable beside the actual Blood binary**, not a `PATH` lookup or a replacement Go CLI. The main executable selects the route and retains the conversation, tool execution, and approval decisions. For SDK inference or listing, it starts one adapter process per request and passes the selected provider and original configuration snapshot over private stdin, not in the arguments. The adapter calls pinned Go provider libraries and returns provider events or model IDs. Use a trusted install directory and trusted config; see [build instructions](../CONTRIBUTING.md#build). No Go compiler is needed at runtime.

An otherwise supported configuration can select the SDK **before native provider I/O**. Common examples are direct Grok or Copilot subscription inference, direct Bedrock, unported model variants or protocols, and route-specific advanced options such as `srv://`, reference-backed credentials, model mappings, `fast`, service tiers, WebSockets, or Responses server-state continuation. Support for these options depends on the route; installing the sibling neither validates an invalid configuration nor grants access. Scoped Claude Code and Grok CLI use experimental, explicit `-p` SDK routes without tools or direct-login fallback. Cursor and Vibe are catalog-only here.

**Inference and listing can differ.** For example, these file references are not interchangeable with literal tokens:

| Configuration | Inference | Listing |
| --- | --- | --- |
| Direct `openai_compatible` or Zen with a file-backed `api_key` | Requires the SDK. | A live lookup can fail even with the SDK. |
| Named `openai` or `zen` over a proxy with a file-backed `proxy.token` | Requires the SDK. | Requires the SDK. |

Direct `openai_compatible` inference with a file-backed custom header also requires the SDK. Keep file references private; a successful lookup does not make an untrusted endpoint safe.

**Model shortcuts are route-specific.** For direct `openai_compatible` inference, a selector such as `fast` or a structured `models` alias can be sent literally instead of resolving as it would in Go. A configured per-model effort or token limit may not reach the wire. Installing the SDK does not fix an already-native selection. Do not rely on these settings to enforce a budget. Never widen an allowlist to get an alias through.

**Do not invoke the SDK as a dry run.** Its Go configuration loader can resolve credentials and perform proxy discovery before sending inference. An SDK listing can consult configured or cached entries as well as the network. A missing helper can therefore explain a failure before HTTP, but is not proof that installing it would succeed. The CLI does not follow a sibling symlink, provide a login flow or try a different account.

Once native discovery, lookup, or inference starts, a failure, denial, or cancellation does not launch the SDK, retry, switch mount or protocol, or fall back to a direct account. An approved tool follow-up is a new request, not a retry. Some routes rediscover the binding for each tool round, while others retain it for one turn. Failed or incomplete tool proposals do not grant permission to execute anything.

Startup text routes also serve eligible `exec --print-only` suggestions, `edit --dry-run` previews and ordinary Web Responses (`POST /ui/v1/responses`). Applying an edit still requires approval. A Web request cannot rebind the server's startup selection or grant tools. Outbound Chat Completions is separate from the server's inbound `/ui/v1/chat/completions` and installed web-agent routes. Foreground transport support does not expand Guardian review, nested workers, swarm, or attached steering; see [Agents and approvals](agents.md).

## Use Antigravity in ask or chat

Install the official `agy` on a trusted `PATH` and make Git available for its neutral working directory. Select `agy-bin:MODEL` at startup. For direct use, set up the personal safe-mode login with the Go CLI's `agy-login`. For delegated use, choose `agy-bin` on the existing Go v2 proxy with supported vault metadata and a scoped certificate; Blood's static-credential proxy does not host shared Antigravity accounts. Delegated failures never try the personal login. Agent defaults can select `agy-bin` for `ask` and `chat`; `edit` requires explicit `-p`, and `exec` is not supported.

Blood negotiates ACP and checks the advertised model and effort. Each tool round stops at the first registered proposal, then starts a fresh ACP request with replayed text and the approved result or denial. There is no persistent ACP conversation, concurrent tool batch or native Antigravity shell. Prompts over 150,000 bytes are rejected. Delegated calls use a temporary home; the neutral directory and restricted profile are not an OS sandbox. Antigravity is not a nested worker route or a Guardian reviewer.
