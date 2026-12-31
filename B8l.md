# B8l — named OpenCode Go profiles through an authorized v2 proxy

On Linux x86-64, standalone Blood `term-llm` can use a custom-named OpenCode Go profile on its existing scoped inference path. The name selects the YAML block and proxy provider. Its `type: opencode-go` selects the adapter and the public metadata family. This adds no CLI flags, YAML settings, model grants or tool permissions. Direct profiles and canonical `opencode-go` routing are unchanged.

## Select the named profile at startup

Use the same Go-compatible YAML and authorized proxy as before. Choose a lower-case custom provider name of at most 64 characters using letters, digits and internal hyphens or underscores, not a built-in name, a `-bin` companion name or an OpenCode proxy subroute. Set `type: opencode-go` explicitly in its own block. Select the name in `proxy.providers` and use it in `-p NAME:MODEL` or `default_provider`. Set `proxy.url` to the proxy root, not an inference mount or operation URL. The values in capitals below are placeholders for the existing proxy URL and token; the model IDs are illustrative.

```yaml
default_provider: workbench
provider_discovery: config
providers:
  workbench:
    type: opencode-go
    model: atlas-example
    allowed_models: [atlas-example]
  research-desk:
    type: opencode-go
    model: lantern-example
    allowed_models: [lantern-example, lantern-example-high]
proxy:
  url: "PROXY_ROOT"
  token: "SCOPED_PROXY_TOKEN"
  providers: [workbench, research-desk]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p workbench:atlas-example 'Check the stream'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p research-desk:lantern-example-high 'Check the stream'
```

The first example assumes a scoped plain model served on Chat Completions; the second assumes the scoped Responses model's metadata advertises `high`. Neither example implies that any proxy serves those IDs. Configure `model` in the selected block or pass it explicitly; the alias does not inherit the canonical default. An omitted `proxy.providers` uses the usual proxy-all selection unless `proxy.direct` exempts the alias or its profile. A list containing only `opencode-go` does not select a named alias. `proxy.providers: []` disables delegation; a supported named custom base can then use its existing direct path, not a proxy fallback.

## How selection and permissions work

1. `GET /_proxy/client/v2/providers` must advertise the exact selected YAML key as its provider `id`, with `family: inference` and one consolidated HTTP route with `profile: opencode-go` and `websocket: false`. Duplicate IDs, colliding route names, unsafe mounts and overlapping routes cannot select a binding. The selected row may omit `config` or provide just `type`, `model` and/or `allowed_models`. Its declared type must not conflict with the YAML type. The advertised mount chooses the destination; the route's `name` need not be the provider key. The canonical entry and other profiles of the same type cannot supply this binding. The delegated caller token replaces direct credentials, and direct endpoint settings and headers are not forwarded.
2. `<mount>/models` supplies availability for that binding. The separate OpenCode metadata catalog still uses `opencode-go` as its lookup key; it is not keyed by the selected profile name. This matches Go: Go binds the discovery provider ID to its advertised mount and uses the OpenCode Go provider type to resolve protocol and effort metadata. The public metadata request carries no proxy or provider credential and cannot select an inference host or mount.
3. A scoped literal ID takes precedence over splitting an effort suffix. Otherwise a scoped base with an advertised effort can resolve to the base model and a separate effort field (for Responses, `reasoning.effort`). The selected profile's exact, case-sensitive `allowed_models`, any applicable agent restrictions, and the selected discovery provider's model restrictions apply to the requested selector and resolved wire model. An allowed variant is not a grant for a denied base. A scalar `models` list is discovery metadata, not an allowance. Neither a catalog listing nor another alias's allowlist grants access.

This extends the existing catalog-resolved, unpinned path to eligible names. It uses the same protocol adapters: Chat Completions and Responses at the mount, and Messages and Gemini under its consolidated subpaths. No pinned encoders are enabled for aliases. The resolver excludes the existing reserved OpenCode Go model families, such as `glm`, `gemini` and `muse`, based on the initial run of ASCII letters (ignoring case). An unavailable model or a suffix not advertised for a scoped base fails before inference. Approved tool continuations keep the resolved binding for the turn. A new named chat or Web turn checks discovery again. Unlike Go's catalog-error fallback, standalone Blood stops on a discovery or lookup failure. Once native I/O begins, it does not retry, start the SDK, switch protocols or fall back to a direct endpoint.

## Shared callers and SDK limits

- `chat -p NAME:MODEL` selects the route when a chat starts. This does not extend live `/model` rebinding, Guardian, attached steering, child or swarm routes.
- Eligible `exec --print-only -p NAME:MODEL` prints a suggestion without running it. `edit --dry-run -p NAME:MODEL -f FILE` previews changes; applying an edit still requires explicit approval.
- Ordinary `serve web -p NAME:MODEL` pins the startup selection for `/ui/v1/responses` and checks policy for each turn. A client cannot use it to change the binding or grant tools. The separate inbound `/ui/v1/chat/completions` route and installed web-agent runtime are unchanged.
- This is inference support, not new live model listing for delegated aliases. Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations and modes outside this native subset, such as named live listings, reserved model families, `srv://` proxy routing, structured model mappings, `fast` selection and credential or header references outside the native subset. The scoped route accepts a literal caller token and the existing supported proxy tags. Simple absolute `file:///` token paths on HTTPS are also eligible; token references that require additional resolution remain on the SDK path. Discovery that advertises separate protocol mounts is not accepted by this native route. The SDK does not make invalid settings valid or bypass a model or tool restriction. Do not change your proxy scope or loosen an allowlist to force the native route.

## Verify offline

From the standalone source directory, use absolute executable paths. Standalone tests physically copy only the CLI into an empty private directory. The fixtures use disposable homes, workspaces, synthetic credentials and numeric loopback peers, including the endpoint selected by `OPENCODE_CATALOG_BASE_URL`. The pinned Go CLI is a comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8l/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8K=/absolute/path/to/B8k/term-llm

for test in tests/test_b8l_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8l_parity.py "$GO" go
python3 -B tests/b8l_parity.py "$B8K" b8k
python3 -B tests/b8l_parity.py "$BLOOD" b8l
```

The differential checks real plain Chat Completions and advertised `high` Responses streams on two profile names with different mounts and model permissions. In the original offline comparison, pinned Go completed both selections; CLI-only B8i and B8k stopped before provider HTTP. B8l and pinned Go streamed both replies on the differential. The B8k parity mode checks that baseline; only candidate mode asserts this release's remaining SDK gaps. The five standalone scripts also cover real read and denied write receipts, Guardian denial, two-turn Web and terminal checks, print-only exec, explicit edit decisions, and the consolidated Messages and Gemini subroutes with tagged HTTPS file tokens. These tests exercise offline transport and permissions, not the availability or authorization of any live proxy, provider, account or model.
