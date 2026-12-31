# B8o — named Grok and Copilot profiles on an authorized v2 proxy

On Linux x86-64, standalone Blood `term-llm` can select a noncanonical provider name explicitly configured as `type: grok` or `type: copilot`. The type selects the protocol implementation; the name selects the provider and its authorization scope. Existing `grok` and `copilot` profiles still work and remain distinct from named profiles. There are no new flags, YAML fields, credential sources, or permissions.

## Configure and select a named profile

Use the same authorized term-llm v2 proxy and Go-compatible configuration. The proxy must advertise an inference provider under each name you use, with one matching `grok` or `copilot` inference route. The name is the key under `providers`, not the route name, mount path, or provider type. Set `proxy.url` to the proxy root, not an inference mount or an operation URL. The uppercase values below are placeholders; model IDs illustrate selection, not live availability or entitlement.

```yaml
default_provider: lab-grok
provider_discovery: config
providers:
  lab-grok:
    type: grok
    model: grok-4.6
    allowed_models: [grok-4.6, grok-4.6-high]
  lab-copilot:
    type: copilot
    model: gpt-4.1
    allowed_models: [gpt-4.1, gpt-5.4, gpt-5.4-high]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  tag: client-lab
  providers: [lab-grok, lab-copilot]
```

```sh
term-llm --config "$CONFIG" models -p lab-copilot --json
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p lab-grok:grok-4.6-high 'Check Grok Responses'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p lab-copilot:gpt-4.1 'Check Copilot Chat Completions'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p lab-copilot:gpt-5.4-high 'Check Copilot Responses'
```

Use the named profile in `default_provider` or select it at startup with `-p NAME:MODEL`. Multiple profiles can share a type without sharing a mount or model permissions. Model listing uses the selected profile's own scoped catalog; it is not a prerequisite for inference and does not grant access. The native listing shows eligible IDs returned by that catalog, not additional IDs merely present on an allowlist. Use the ordinary `models` command shown above for compatibility with Go.

## Binding, tags, and model policy

Go selects advertised inference providers by provider ID and binds the matching configured name. The route profile determines the protocol, and Go rejects a conflict with an explicit local type. In the native subset the local type must be explicit for a named profile. The client uses the exact selected name when checking provider restrictions, finding the mount, applying local and scoped model restrictions, and identifying the startup route. A missing, conflicting, or ambiguous binding never borrows the canonical mount or another named mount. Listing the type in `proxy.providers` does not select a named profile. A `proxy.direct` exception for either the exact key or its canonical profile excludes it from this proxy path. Credentials come from this v2 proxy binding, not a local Grok or GitHub login or another provider's settings.

- Grok streams to `/responses` on its selected mount. A plain model ID does not add an inference catalog lookup; an effort-suffixed selection uses that mount's `/models` to resolve the wire ID and effort.
- Copilot resolves the model against `/models` on its selected mount. Catalog metadata selects Chat Completions or Responses under the existing Copilot rules. An eligible effort is sent as `reasoning_effort` or `reasoning.effort`, respectively. An exact catalog ID takes precedence over splitting a suffix. The Responses example assumes the catalog advertises Responses and `high` for `gpt-5.4`.
- Both the requested selector and a different resolved wire ID must satisfy each applicable native allowlist. A catalog or a scalar `models` list describes choices, not permissions. Approved tool follow-ups keep the same binding, protocol, bearer, model, and effort within the turn; they do not repeat discovery or change profiles.

`proxy.tag` is optional attribution, not an access grant. The existing tag rules also apply to named profiles. The client appends the tag once to an untagged proxy-issued caller token (`sk-tlp-` followed by 64 lowercase hex digits) and uses that bearer on `GET /_proxy/client/v2/providers`, scoped catalog requests, and inference. Do not append the tag yourself. Use a 1–64 character ASCII label starting with a letter or digit, with letters, digits, `.`, `_`, or `-` after the first character. Digit-leading labels and YAML-like words `true`, `false`, `null`, `yes`, `no`, `on`, `off`, `y`, and `n` (case-insensitive) still need the SDK, even when quoted: the native YAML reader does not retain quoting. Omit `tag` to preserve untagged behavior.

## Shared callers and remaining SDK dependencies

- `chat -p NAME:MODEL` selects the named route at startup. Ordinary `serve web -p NAME:MODEL` uses its startup selection for inbound `/ui/v1/responses` and checks policy each turn. An inbound request cannot change the binding or grant tools. The separate inbound `/ui/v1/chat/completions` endpoint and installed web-agent runtime are unchanged.
- `exec --print-only -n 1 -p NAME:MODEL` prints a suggestion without running it. `edit --dry-run -p NAME:MODEL -f FILE` previews a change; applying it still requires explicit approval. Existing tool, workspace, and Guardian restrictions apply. Named startup selection does not extend live `/model` switching, Guardian reviewer routing, child or swarm runs, or attached steering.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations outside this subset, such as direct subscription login and inference, reference-backed caller tokens for these named profiles, `srv://` routing, `fast`, mapped model entries, an explicit provider `url`, and extra provider settings such as `reasoning`. Use ordinary, unreserved profile names up to 64 ASCII characters, starting with a letter and using letters, digits, `_`, or `-`; avoid YAML boolean or null spellings. No provider-local proxy bindings, direct exceptions, `xai`, or Grok Build CLI (`grok-bin`) behavior is added here. The SDK does not grant access or make invalid configurations valid. Once native I/O starts, a failure does not cause a replay, SDK launch, protocol switch, or direct fallback.

## Verify offline

From the standalone source directory, pass absolute executable paths. The fixtures physically copy only the CLI into an empty private directory and use disposable homes, workspaces, and numeric loopback peers. Go is a comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8o/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8N=/absolute/path/to/B8n/term-llm

for test in tests/test_b8o_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8o_parity.py "$GO" go
python3 -B tests/b8o_parity.py "$B8N" b8n
python3 -B tests/b8o_parity.py "$BLOOD" b8o
```

The differential exercises named Grok Responses, Copilot Chat Completions, and Copilot Responses with and without a tag, including paired tool-result follow-ups. The evergreen checks cover binding and catalog isolation, authorization failures, and shared-caller approval boundaries, including a separate Guardian denial on a default named startup. Version-specific parity checks cover the prior standalone baseline and remaining candidate SDK dependencies. These offline transport and policy checks do not certify any live proxy, service, account, or model.
