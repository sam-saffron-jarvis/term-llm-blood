# B8f — native delegated OpenCode Go for plain model IDs

On Linux x86-64, the standalone Blood `term-llm` can stream **Chat Completions, Responses, Messages and Gemini** for plain, unpinned model IDs outside the reserved pinned families through an eligible OpenCode Go proxy configuration. The provider is the canonical `opencode-go` entry. There are no new CLI options, YAML fields or pinned model IDs. Existing pinned routes, direct configurations and `models -p opencode-go` retain their previous behavior.

## Which selectors qualify

Existing pinned models and supported effort spellings take precedence. The new delegated lookup is for **distinct families**, not for guessing mistyped pinned selectors. The family is the initial run of ASCII letters, ignoring case and stopping at a digit or separator. B8f reserves the families in the pinned table: `beam`, `cat`, `claude`, `crouton`, `deepseek`, `gemini`, `glm`, `gpt`, `grok`, `hungerg`, `hy`, `iceman`, `kimi`, `longcat`, `mimo`, `minimax`, `muse`, `qwen`, `space`, `step`, `subq`.

An unrecognized version or variant in one of these families stays on its existing SDK path without a native lookup, even when explicitly allowed. For example, `glm-5.9` does not initiate discovery; `GLMatrix-71.9-evaluation` has a different family and can be resolved if permitted and available. A custom name can use Gemini or Responses based on metadata without starting with `gemini` or `muse`. This restriction does not change direct custom-base routing.

## Select the provider and model at startup

Use the existing Go proxy configuration. For a disposable test, substitute the numeric loopback proxy URL, scoped fixture token and plain fixture model ID in this example. The proxy URL is the proxy root, not the inference mount or the public catalog URL.

```yaml
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: "FIXTURE_MODEL"
    allowed_models: ["FIXTURE_MODEL"]
proxy:
  url: "http://127.0.0.1:PORT"
  token: "FIXTURE_PROXY_TOKEN"
  providers: [opencode-go]
```

The native route accepts an explicit canonical proxy allowlist, as shown, or the existing proxy-all form with `proxy.providers` omitted and no `opencode-go` direct exception. This launch path accepts a literal proxy bearer token. It does not open token files. `proxy.providers: []` does not delegate any provider.

Point `OPENCODE_CATALOG_BASE_URL` at a separately bound numeric loopback metadata peer when testing. It takes an HTTP(S) base URL without credentials, query or fragment, not a full endpoint. The CLI preserves a path prefix and appends `/api.json`. Like Go, the default is `https://models.opencode.ai`, so the default metadata endpoint is `https://models.opencode.ai/api.json`. The included tests set the override themselves.

```sh
term-llm --config "$FIXTURE_CONFIG" ask --text --no-search --no-session \
  --tools none -p "opencode-go:$FIXTURE_MODEL" check
```

## Which request goes where

1. The CLI uses the configured proxy token for `GET /_proxy/client/v2/providers`. It requires one consolidated `opencode-go` route for this provider, binds the mount supplied by discovery and requests `<mount>/models` on the same proxy. The scoped list must contain the selected model. Existing provider and applicable agent allowlists, as well as model restrictions in proxy discovery, still apply. A model entry in either response is not permission to bypass local policy. The scoped `/models` response is an availability list, not a protocol or destination selector.
2. Only after the scoped match does the CLI fetch the separate public metadata document. It looks under `opencode-go`, using the exact ID from the scoped list as the metadata key. The scoped match is case-insensitive, but the plain wire model keeps the caller's spelling and local `allowed_models` remains exact. As in Go, the first nonempty hint wins: the model's `provider.endpoint`, then its `provider.npm`, then the `opencode-go` entry's `npm`. A hint classifies the protocol only; even a URL-shaped hint cannot choose a host or mount. If valid public metadata has no matching entry, the eligible distinct-family ID uses Go’s Chat Completions default. Go’s Muse Spark and Gemini prefix defaults do not override the delegated family gate.
3. The CLI sends the prompt only to the bound proxy. Messages and Gemini use subpaths of the primary mount, not separately selected providers. For a mount `M`, the streaming operations are:

   | Family | POST path | Scoped token header |
   | --- | --- | --- |
   | Chat Completions | `M/chat/completions` | `Authorization: Bearer …` |
   | Responses | `M/responses` | `Authorization: Bearer …` |
   | Messages | `M/messages/v1/messages` | `x-api-key` |
   | Gemini | `M/gemini/models/{model}:streamGenerateContent?alt=sse` | `Authorization: Bearer …` and `x-goog-api-key` |

The public metadata GET carries **no** provider or proxy credential, configured provider headers, OpenCode client/session attribution, prompt or tool results. It cannot grant a model, authorize a tool, or send inference to a URL from its response. As in Go, a delegated binding replaces the direct base and credential and drops direct configured headers; discovery does not authorize their forwarding. The scoped lookup and inference requests carry OpenCode client/session attribution, and Responses also carries `session_id`. Gemini encodes the model as one path segment. Responses uses HTTP SSE with `store: false`, not server-side conversation state. Messages and Gemini use the portable tool loop rather than provider-native search.

An invalid catalog base is rejected before discovery. A scoped miss or lookup failure, or a failed public HTTP request or invalid public JSON, stops the native turn. This is stricter than Go's fallback behavior. Discovery, scoped availability and public metadata responses are limited to 1 MiB, 4 MiB and 8 MiB respectively; scoped availability is also limited to 4,096 rows. Discovery and public metadata each have at most 10 seconds within the shared request deadline. After native I/O starts, errors and cancellation do not trigger an SDK launch, a retry, or a switch to direct inference. Approved tool follow-ups reuse the resolved binding within the turn; a new Web turn rechecks policy and resolves against the startup configuration.

## Permissions and remaining SDK paths

Select the route at startup with `ask` or `chat`. Other existing foreground callers can use it within their normal permissions: `exec --print-only` prints a suggestion without executing it; `edit --dry-run` previews the diff, and applying an edit still requires explicit approval. Ordinary Web Responses (`POST /ui/v1/responses`) uses the server's startup-pinned selection and per-turn policy. A Web client cannot switch the provider or grant itself tools. The separate inbound `/ui/v1/chat/completions` endpoint and installed web-agent runtime are not extended by this work. Guardian, child and swarm runs, attached steering and `/model` live rebinding retain their existing restrictions.

Keep the matching `term-llm-provider-sdk` sibling for supported configurations and modes outside this subset. Examples include unpinned delegated selectors ending in recognized effort suffixes (even when the suffix looks like part of the model ID), the special `fast` selector, named provider aliases, provider-specific proxy settings, tagged proxy or `srv://` routing, and configured model mappings. Proxy credential references (including `file:///`) and settings requiring SDK resolution stay on the existing path. Direct OpenCode Go paths are unchanged: eligible custom-base routes and existing pinned support still work as before; this release does not add an unpinned default public API route. An ineligible native route does not probe the proxy or public catalog before existing fallback handling. Disabled, invalid or disallowed configurations do not become eligible by installing the SDK. Do not change your proxy selection or relax an allowlist to force the native path.

## Verify offline

From the standalone source directory, give each test an absolute path to the executable. The standalone tests physically copy only the CLI into an empty private directory and use disposable homes and workspaces with numeric loopback peers, synthetic data and no external fallback. Do not use a real provider account or an operator profile.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b8f_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done

GO=/absolute/path/to/pinned/go/term-llm
B8E=/absolute/path/to/accepted/B8e/term-llm
python3 -B tests/b8f_parity.py "$GO" go
python3 -B tests/b8f_parity.py "$B8E" b8e
python3 -B tests/b8f_parity.py "$BLOOD" b8f
```

The differential compares discovery, scoped availability, isolated metadata, protocol selection and the streamed reply. Pinned Go and standalone B8f completed all four loopback streams with the original fixture IDs and again with one new ID held constant across the four protocols. The accepted B8e CLI, copied without its SDK, made no HTTP requests and reported the missing SDK in all four cases, matching the earlier B8b control. The reusable tests exercise real workspace reads and paired tool results, scoped model denials, and terminal failures without replay. The `b8f` parity mode also checks this version’s SDK-only cases (delegated effort suffixes, tagged proxy, configured models, aliases and file tokens) plus reserved-family and live-switch restrictions without requiring future releases to keep those gaps. These checks exercise offline transport and policy; they do not certify a public service, a real account or any particular model's availability.
