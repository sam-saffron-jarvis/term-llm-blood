# B8u — named OpenCode Zen profiles through a v2 proxy

On Linux x86-64, standalone Blood `term-llm` can use a custom-named `type: zen` profile on an authorized term-llm v2 proxy, with or without `proxy.tag`. The name selects the proxy grant, mount, and model policy; `type: zen` selects the outbound Chat Completions adapter. This adds no YAML fields, flags, credentials, or permissions. Canonical `zen`, direct Zen, and other provider families keep their existing routes.

## Configure and select a profile

Use an unreserved lowercase ASCII name under `providers`, starting with a letter and using only letters, digits, `_`, or `-` (up to 64 characters). Do not use a built-in name, a reserved proxy route ID, a `-bin` name, or a YAML boolean or null spelling. Set `type: zen` explicitly. If `proxy.providers` is present, list the exact name: `zen` alone does not delegate `team-zen`. An omitted list uses existing proxy-all behavior, subject to `proxy.direct`; an empty list disables delegation. A direct exception for the name or profile is not a delegated route. Set `proxy.url` to the proxy root, not a mount or operation URL. Use a supported HTTPS root, or numeric loopback with an explicit port for local HTTP.

The URL and token below are placeholders. Use a model your selected profile actually allows.

```yaml
default_provider: team-zen
provider_discovery: config
providers:
  team-zen:
    type: zen
    model: deepseek-v4-flash
    allowed_models: [deepseek-v4-flash]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [team-zen]
  tag: client-team
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p team-zen:deepseek-v4-flash 'Explain this in one sentence.'
term-llm --config "$CONFIG" models -p team-zen --json
```

Use `-p NAME:MODEL` to choose the startup binding explicitly, or configure `default_provider` and the model in that exact profile. Use `-p NAME` with `models`; listing needs no startup model. The named profile does not inherit the canonical `zen` model or allowlist. A model hint in discovery does not replace the native startup selection.

Omit `proxy.tag` for untagged requests. A tag is attribution, not a grant. For tagged requests, provide an untagged proxy-issued token (`sk-tlp-` followed by 64 lowercase hexadecimal digits). The client appends the tag once and uses the same bearer for discovery, listing, and inference. For the native route, choose a 1–64 character ASCII label starting with a letter and containing only letters, digits, `.`, `_`, or `-`; digit-leading and YAML-like labels such as `true` stay outside this subset.

## Traffic, tools, and model listing

- `GET /_proxy/client/v2/providers` must identify the exact selected name as an inference provider with a single compatible `zen` route. Its optional provider settings can confirm the type, advertise a model hint, or narrow `allowed_models`; extra request settings are not supported. A `websocket` flag in the route advertises capability, not a requirement to upgrade. The advertised mount, not the canonical profile, a route name, or a direct `base_url`, determines the destination. Missing, conflicting, ambiguous, or unsafe discovery is an error. Streaming uses HTTP `POST <mount>/chat/completions` and Server-Sent Events, not WebSocket or Responses. Requests use the proxy caller bearer, not the direct provider's key or headers.
- The selected profile and the exact discovery record constrain the requested and resolved wire model, along with applicable agent rules. A nonempty `allowed_models` list in either place is exact and case-sensitive. An ask does not have to list models first. An approved local tool result is sent as a `role: tool` message paired with the original `tool_call_id`, on the same selected binding. Selecting this route does not enable or approve tools or workspace access, or alter Guardian policy.
- The named proxy adapter normalizes the identifier spellings `bigpickle` and `big_pickle` (case-insensitive) to `big-pickle`. Use literal model IDs: a spelling containing spaces cannot be checked against both exact policies and is not accepted on this route. For a restricted profile, prefer `big-pickle`; an identifier alias and its resolved ID must both be authorized. An exact lowercase suffix `-minimal`, `-medium`, `-xhigh`, `-high`, `-low`, or `-max` becomes `reasoning_effort` on a request for the base model ID, unless the request already supplies an explicit effort. Both the suffixed selector and the base ID must be allowed.
- Plain `models -p NAME` queries `GET <mount>/models` for the same exact binding. It reports only returned IDs permitted by the selected local and discovered restrictions. Zen filters Big Pickle and IDs ending in `-free` case-insensitively; that filter is not an inference denylist, and appearing in the list does not grant permission. Native JSON has zero `input_price` and `output_price` placeholders, not actual prices. No public pricing or reasoning metadata is fetched. `--stale` is the local/configured view, not a live check; `--refresh` is not supported for this route.

The pinned Go client also selects the discovery entry by ID, uses its advertised route for chat and listing, and substitutes the proxy caller credential for direct credentials and headers. Go's Zen lister treats the proxy mount as a custom API base, filters free IDs, and does not enrich the delegated list with public metadata. Native Blood applies both allowlists even when both are explicitly set; Go can prefer local fields when merging discovery and can include additional listings or metadata. Compare the admitted returned IDs, not the JSON byte for byte.

Once native I/O starts, a failure does not trigger a retry, redirect, SDK launch, or switch to the canonical or direct route. A successful tool follow-up is a new request on the authorized binding, not a retry.

## Shared callers and SDK boundary

- `chat -p NAME:MODEL` and ordinary `serve web -p NAME:MODEL` can use this startup selection. Web Responses (`POST /ui/v1/responses`) uses the startup binding and still checks policy on each turn. An inbound request cannot rebind the provider or grant tools. Outbound Zen Chat Completions does not add support to the separate inbound `/ui/v1/chat/completions` endpoint or the installed web-agent runtime.
- `exec --print-only -p NAME:MODEL` prints a suggestion without executing it. `edit --dry-run -p NAME:MODEL -f FILE` previews a proposed change without writing it. Applying an interactive edit still requires explicit approval. Use a new launch to select a different binding; this wave does not extend live `/model` rebinding, attached steering, child, swarm, or Guardian routing.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations and modes outside this native subset, such as `srv://` roots, provider-local proxy settings, caller credential references, structured model configurations, or `fast` selection. Unsupported or contradictory discovery learned after native I/O is an error, not an SDK handoff. The sibling does not make a denied or invalid configuration valid; do not weaken an allowlist or change a proxy grant to force a native route.

## Verify offline

From the standalone source directory, use absolute executable paths:

```sh
BLOOD=/absolute/path/to/B8u/term-llm
B8T=/absolute/path/to/B8t/term-llm
GO=/absolute/path/to/pinned/go/term-llm

for test in tests/test_b8u_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8u_parity.py "$GO" go
python3 -B tests/b8u_parity.py "$B8T" b8t
python3 -B tests/b8u_parity.py "$BLOOD" b8u
```

Standalone fixtures copy only the CLI into an empty private directory and use disposable state and loopback peers. The pinned Go client is a test comparator, not a runtime dependency. Go passed the canonical control, tagged and untagged named tool round trips, Big Pickle normalization, an effort suffix, a second alias with its own model and mount, and the selected mounted catalog. Its tool journeys used explicit one-session workspace approval. Standalone B8t passed the canonical control but required the SDK before HTTP for the named asks and listing. Standalone B8u passed the matching positive journeys, scoped model denials, and version-specific SDK boundaries. The named path discovered once per turn, then sent both the initial request and its tool receipt to the same mount. Canonical Blood Zen retained its existing discovery on each tool round. Shared checks also exercised a fresh discovery after a policy change, an independent Guardian denial, print-only exec, and interactive edit refusal and approval. These offline tests exercise transport and policy; they do not certify any live proxy, provider, account, or model.
