# B8t — named OpenAI Responses profiles on an authorized v2 proxy

On Linux x86-64, standalone Blood `term-llm` can use an explicitly configured, custom-named `type: openai` profile through an authorized term-llm v2 proxy, with or without `proxy.tag`. The profile name selects the authorization scope; the type selects the OpenAI Responses adapter. Canonical `openai` stays separate, and existing direct OpenAI routes are unchanged. This does not add a route for `openai_compatible`, ChatGPT, or any other provider family. No new flags, YAML fields, or permissions are required.

## Select a named profile

Use an unreserved lowercase profile name under `providers` and keep the existing Go-compatible configuration. Use up to 64 ASCII characters, starting with a letter and containing only letters, digits, `_`, or `-`. Avoid built-in names, reserved route IDs, `-bin` names, and YAML boolean or null spellings. If `proxy.providers` is set, list the exact profile name; listing only `openai` does not delegate another name. Omitting `proxy.providers` uses the existing proxy-all behavior subject to direct exceptions. An explicit `proxy.direct` exception for the name or adapter prevents the new scoped route. An empty list disables delegation. Set `proxy.url` to the proxy root, not to a mount or operation URL.

The URL and caller token below are placeholders. Replace the example model ID with one authorized for your profile.

```yaml
default_provider: team-responses
provider_discovery: config
providers:
  team-responses:
    type: openai
    model: gpt-5.4
    allowed_models: [gpt-5.4]
    use_previous_response_id: false
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [team-responses]
  tag: client-team
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p team-responses:gpt-5.4 'Explain this in one sentence.'
term-llm --config "$CONFIG" models -p team-responses --json
```

Use `-p NAME:MODEL` for explicit startup selection or set `default_provider` and the named profile's `model`. Use only the profile name with `models`. For native inference supply a model in the selected block or by explicit selector. Listing does not require a default. The named profile does not inherit the canonical profile's model or scope. Discovery confirms the binding and its restrictions; it does not replace the startup model.

Omit `tag` for an untagged request. The tag is attribution, not a grant. When using it, supply an untagged proxy-issued caller token (`sk-tlp-` followed by 64 lowercase hexadecimal digits). The client appends the tag once and uses that same bearer for discovery, listing and inference; do not append it yourself. For the native path use a 1–64 character ASCII label starting with a letter and containing only letters, digits, `.`, `_`, and `-`. YAML-like labels such as `true`, `on` and `null`, and digit-leading labels, stay on the SDK path even if quoted.

## Routing, tools and model listing

1. Discovery (`GET /_proxy/client/v2/providers`) must return the exact configured name as an inference provider with one compatible `openai` route. The advertised mount, not the type, route name, or profile spelling, determines the destination. Missing, unsafe, conflicting, or ambiguous discovery fails closed; there is no fallback to a canonical or neighboring mount. A `websocket` capability in discovery does not request a WebSocket connection. Discovery may advertise the type, model hint, and allowlist, with WebSocket and server-state options omitted or set to `false`. Other advertised request settings, such as model mappings or server-state continuation, are rejected on the native route before inference or listing.
2. Inference streams over HTTP at `<mount>/responses`, using the proxy caller bearer rather than direct provider credentials or configured provider headers. The selected profile and its discovery record constrain model selection, in addition to any applicable agent restrictions. If the native OpenAI adapter recognizes an effort suffix, such as `-high` on `gpt-5.4-high`, both the full selector and the resolved model ID must pass the applicable restrictions. When allowed, the base ID and `reasoning.effort` go on the wire. An ordinary request does not first fetch a model catalog. Approved function tools run under the existing local rules; a follow-up carries the call and its paired output to the same binding and model. Native requests use `store: false` and replay input rather than relying on `previous_response_id`. Setting `use_previous_response_id: false` explicitly also selects stateless continuation in Go.
3. Live `models -p NAME` reads `<mount>/models` for that exact name. The native command reports returned IDs admitted by the selected local and discovery allowlists; it does not import another profile's IDs, add configured-only IDs, or consult a separate public catalog. The output is not a permission grant. The existing local `--stale` view is not a live check; `--refresh` is not supported for this route.

The pinned Go client also selects the profile by discovery ID, uses its route for `/responses` and `/models`, and drops direct credentials and headers from the delegated binding. Go supports additional Responses options, including server-state continuation, and can list configured allowlist entries that its upstream catalog did not return. Blood's native allowlist intersection and ID-only display need not reproduce Go's catalog metadata or presentation.

After native I/O begins, a failed discovery, rejected response, interrupted stream, or failed catalog request does not retry, open the SDK, change protocol, or go direct. A normal tool follow-up is a new request on the authorized binding, not a retry.

## Shared callers and SDK limits

- `chat -p NAME:MODEL` selects the route at startup. Ordinary `serve web -p NAME:MODEL` uses its startup selection for `/ui/v1/responses`. Policy still applies on each turn. An inbound request cannot change the binding or grant tools. This does not extend live `/model` rebinding, attached steering, the inbound `/ui/v1/chat/completions` endpoint, or the installed web-agent runtime.
- `exec --print-only -p NAME:MODEL` prints a suggestion without executing it. `edit --dry-run -p NAME:MODEL -f FILE` previews changes; applying them still requires explicit approval. Existing Guardian, child, swarm, workspace, and tool restrictions are unchanged.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported local configurations and modes outside this native subset, such as `srv://` roots, provider-local proxy settings, caller credential references, structured model mappings, `fast` selection, WebSocket inference, or advanced Responses options such as explicitly enabling server-state continuation. Incompatible settings learned during discovery are errors, not an SDK handoff. The SDK does not make a denied or invalid configuration valid. Do not loosen a proxy grant or allowlist to switch transports.

## Verify offline

From the standalone source directory, pass absolute executable paths:

```sh
BLOOD=/absolute/path/to/B8t/term-llm
B8S=/absolute/path/to/B8s/term-llm
GO=/absolute/path/to/pinned/go/term-llm

for test in tests/test_b8t_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8t_parity.py "$GO" go
python3 -B tests/b8t_parity.py "$B8S" b8s
python3 -B tests/b8t_parity.py "$BLOOD" b8t
```

The standalone fixtures physically copy only the CLI into an empty private directory and use disposable state and numeric loopback peers. Go is a comparator, not a runtime dependency. In the offline comparison, pinned Go and B8t passed the canonical control, the tagged and untagged named tool round trips, and a second tagged alias with its own model and mount. The second alias listed only its own authorized model and rejected the first alias's model without inference. Standalone B8s completed the canonical control but stopped before HTTP for the named asks and listing. Both Blood versions retain the canonical discovery on each tool round; the B8t named path discovers once within a turn. The Go fixture approves only disposable workspace access for the current session. Evergreen cases cover listing and mount isolation, model and approval boundaries, an independent Guardian denial, and shared callers. Candidate parity mode tracks version-specific SDK dependencies. These tests exercise offline transport and policy; they do not certify any live proxy, service, account, or model.
