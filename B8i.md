# B8i — Copilot inference through an authorized v2 proxy

On Linux x86-64, the standalone Blood `term-llm` can stream GitHub Copilot inference through an existing authorized term-llm v2 proxy. Select the provider and model at command startup. This adds no flags, YAML settings, account access, or tool permissions.

## Select Copilot at startup

Keep the same proxy root, scoped caller token, and model restrictions that you use with Go. The standalone route uses the canonical `providers.copilot` block and a global, untagged proxy that selects `copilot` with a literal caller token. The proxy must advertise an inference provider named `copilot` with the `copilot` route profile. The configured URL is the proxy root, not the advertised mount or an operation URL. For example, the offline controls use this configuration shape (values in capitals are placeholders):

```yaml
default_provider: copilot
provider_discovery: config
providers:
  copilot:
    model: gpt-4.1
    allowed_models: [gpt-4.1, gpt-5.4]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_TOKEN"
  providers: [copilot]
```

```sh
term-llm --config "$CONFIG" models -p copilot --json
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p copilot:gpt-4.1 'Check the stream'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p copilot:gpt-5.4 'Check the stream'
```

`gpt-4.1` and `gpt-5.4` are the offline Chat Completions and Responses controls, respectively, not a fixed list of supported IDs or a claim about live availability. The scoped catalog, local and proxy model restrictions, and applicable agent policy still govern the selection. The `models` command is unchanged: listing an ID does not grant access or prime inference, and it is not a prerequisite to `ask` or `chat`.

## How the route is chosen

1. `GET /_proxy/client/v2/providers` authenticates to the configured proxy with its scoped token and discovers the matching Copilot mount.
2. `GET /models` under that mount resolves the selected ID from the same binding. Copilot listing metadata excludes non-chat entries, hidden picker entries, and policy-disabled entries. A single advertised `/chat/completions` or `/responses` endpoint takes precedence over model-name conventions, including for unfamiliar IDs. If the row advertises both or neither of these endpoints, the client uses Go’s model-name preference. A missing or ineligible row fails closed; the client does not guess a route for an unlisted model.
3. The CLI sends a streaming `POST /chat/completions` or `POST /responses` under that same mount. The scoped bearer token stays on the binding. Catalog and inference requests carry Copilot’s client, editor, integration, intent, and API-version headers; inference also sends the Copilot vision header and requests an event stream. The client does not read a local GitHub login, exchange a token, or send inference to a direct endpoint. After native I/O begins, a failure does not switch protocols, start the SDK, or replay the request.

An exact catalog ID takes precedence over treating a trailing word as a reasoning-effort suffix. An advertised effort selector uses the canonical catalog ID on the wire and sends effort separately (`reasoning_effort` for Chat Completions or `reasoning.effort` for Responses). When the catalog advertises a recognized inference endpoint but no efforts, the client omits the effort. Both the selection and the resolved wire ID must pass policy. Listing the base ID does not grant permission to use an effort variant, or vice versa.

Go uses the same scoped profile and Copilot catalog metadata and can reuse a persistent, binding-scoped catalog cache. Standalone inference resolves against the current binding without needing that cache. A positive `--max-output-tokens` is capped by the applicable model limits; the cap travels as `max_tokens` on Chat Completions and `max_output_tokens` on Responses. Approved tool follow-ups use the same binding and resolved model for the turn. Chat Completions carries the tool call and paired tool message; Responses carries the call, paired output and any associated encrypted reasoning in its input rather than relying on `previous_response_id`. The encrypted items are not added to stored history. Incomplete or refused batches do not dispatch tools. For Responses, the `session_id` header and `prompt_cache_key` carry an opaque identifier generated for the turn rather than a local session ID; it is reused within that turn, not across separate user turns. After a successful chat request, the existing context meter and history fitting use the scoped input budget. Explicit prompt/input limits take precedence; a context-only row reserves up to 20,000 tokens for output. This does not add a tokenizer, a hard preflight prompt limit, or Go’s automatic compactor.

## Shared callers and remaining SDK dependencies

- `chat -p copilot:MODEL` selects the route at launch. This does not add a Guardian reviewer route or extend `/model` live rebinding. Ask and chat advertise batched tool proposals as in Go. Existing approvals and tool/workspace policies still apply to each call; listing or selecting a model is not a grant.
- `exec --print-only -n 1 -p copilot:MODEL` prints a suggestion without running it. `edit --dry-run -p copilot:MODEL -f FILE` previews an edit; applying changes still requires explicit approval.
- For ordinary `serve web -p copilot:MODEL`, the inbound `/ui/v1/responses` endpoint uses the startup selection and checks policy for each turn. The outbound choice of Chat Completions does not change the separate inbound `/ui/v1/chat/completions` endpoint or the installed web-agent runtime.
- Keep the matching `term-llm-provider-sdk` sibling for supported Copilot configurations and modes outside the native subset, including direct Copilot login and inference, noncanonical provider names, `fast` selection, mapped model entries, an explicit provider `url`, and tagged or file/secret-backed proxy tokens. Extra provider settings such as `reasoning` and header references are outside this path. Static `base_url`, `api_key`, and literal inference headers are not forwarded to the proxy. The client supplies the protocol headers itself. A per-provider `proxy` block is not valid Go configuration for Copilot.
- The selected provider’s discovery config can supply `type`, `allowed_models`, and a matching `model`; additional settings or competing routes fail closed after discovery. Discovery is bounded to 1 MiB, the catalog and each stream to 8 MiB. Installing the SDK does not grant access, and an authorization or catalog failure does not bypass the selected proxy or an allowlist.

## Verify offline

Run from the standalone source directory with absolute executable paths. The fixtures use disposable homes and workspaces and synthetic numeric loopback peers. Standalone checks copy the CLI into an empty private directory without its SDK sibling. The pinned Go CLI is a comparison executable, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8i/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8H=/absolute/path/to/B8h/term-llm

for test in tests/test_a34_coplist.py tests/test_b8i_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8i_parity.py "$GO" go
python3 -B tests/b8i_parity.py "$B8H" b8h
python3 -B tests/b8i_parity.py "$BLOOD" b8i
```

With identical synthetic configurations, pinned Go and standalone B8i streamed both routes after discovery and the scoped catalog request. Each also completed a real `read_file` follow-up over each protocol. Go additionally offers `manage_workspace` and requires a one-session workspace decision in this fixture; Blood retains its existing restricted `read_file` grant. CLI-only B8h stopped before HTTP with a missing SDK in all four cases. Only the version-specific candidate mode checks this release’s missing-SDK cases. The reusable tests exercise catalog-driven routing for a novel ID, real file reads and tool-result continuations, failures without retry or fallback, and the existing approval boundaries of shared callers. These checks establish offline transport and policy behavior, not availability or authorization on any live account, proxy, service, or model.
