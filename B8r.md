# B8r — live model listing for named, delegated OpenCode Go profiles

On Linux x86-64, standalone Blood `term-llm` can list models for explicitly configured, named `opencode-go` profiles delegated to an authorized term-llm v2 proxy. This is a listing change, not an inference upgrade. Canonical `opencode-go`, direct profiles, and pinned inference keep their prior behavior. There are no new flags, YAML fields, or permissions.

## List models by profile name

Keep your existing Go-compatible configuration. The key under `providers` identifies the profile; `type: opencode-go` identifies its adapter. Use an unreserved lowercase name up to 64 characters, starting with a letter or digit and containing only letters, digits, hyphens, or underscores. Avoid built-in names, YAML boolean or null spellings, `-bin` companion names, and OpenCode proxy subroutes. When `proxy.providers` is set, include each exact profile name you intend to delegate. An entry for `opencode-go` alone does not select a named profile, and an exception under `proxy.direct` for the name or type excludes it. Omitting `proxy.providers` delegates all profiles except direct exceptions; `proxy.providers: []` disables delegation. Point `proxy.url` at the proxy root, not a mount or a `/models` endpoint. Listing does not require a configured default model.

The URL, token, and model IDs below are placeholders. Each profile needs its own advertised binding; two profiles can have completely different model inventories.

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
    allowed_models: [lantern-example]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [workbench, research-desk]
```

```sh
term-llm --config "$CONFIG" models -p workbench
term-llm --config "$CONFIG" models --provider research-desk --json
term-llm --config "$CONFIG" models -p research-desk --stale --json
```

Use a provider name, not `NAME:MODEL`, with `models`. Omit `-p` to list the configured default. Plain output identifies the selected profile; `--json` is a JSON array of model records with `id` fields. On Blood, `--stale` keeps the existing local configuration listing and makes no availability check. Use the command without `--stale` for a live lookup; `--refresh` is not supported on this native delegated route. Direct and SDK-only profiles keep their existing dispatch behavior.

## Binding and visibility

1. `GET /_proxy/client/v2/providers` must identify the exact YAML key as an inference provider and advertise one consolidated `opencode-go` route (`websocket: false` or omitted for listing). The client uses the advertised mount; it does not derive a mount from the name, guess one from the type, or borrow another profile's route. A missing, conflicting, or ambiguous binding fails closed.
2. `GET <mount>/models` supplies the live IDs for this profile. Both requests use the proxy-issued caller credential, not a direct OpenCode subscription key or local provider headers. Public OpenCode metadata is keyed by the adapter type `opencode-go`, not by the profile name. Its separate request carries no proxy or provider credential. It can annotate scoped IDs or mark them deprecated; it cannot supply availability, replace the scoped probe, or choose a route. If optional public metadata is unavailable, the list still uses the scoped response. If `OPENCODE_CATALOG_BASE_URL` cannot be prepared, listing skips the public request without trying a different origin. This does not relax metadata checks during inference.
3. The selected YAML profile and its discovery record both limit visibility. An explicit local `allowed_models` entry can appear as a configured choice if discovery permits it, even when it was not returned live. If YAML omits the allowlist, discovery can supply configured choices. An explicit `allowed_models: []` does not add pins from discovery, and still respects the discovered ceiling on live IDs. An explicit allowed choice can still appear without live metadata, including when its live entry was marked deprecated. Such a choice does not certify availability or grant inference. IDs from another profile or only from public metadata are not imported. Literal IDs with effort-like suffixes stay literal; listing does not manufacture suffixed IDs from effort hints.

The pinned Go reference also binds the profile by discovery ID, queries that mount's model endpoint, and joins public metadata by live ID. Go can include additional metadata and configured pins, and it uses discovered `allowed_models` as a default when local policy does not set it. Blood retains the discovery restriction even when local `allowed_models` is set. Both ceilings are exact and case-sensitive. Unlike Go’s more permissive display of some effort variants, Blood does not treat an allowed base as permission to list a separate suffixed ID or advertise a blocked effort. It sorts live IDs, removes exact duplicates, and appends admitted pins. Live JSON prices default to `-1` (unknown); configured-only pins use `0` defaults, not pricing quotes. Display names, token counts and pricing metadata are not reproduced. Output need not match Go byte for byte. Blood's local `--stale` mode is not Go OpenCode Go flag parity.

## Inference, UI and SDK limits

Use `NAME:MODEL` only in callers that already support startup model selection. In terminal chat, `/model` still shows the current selection and `/model NAME:MODEL` only accepts selections already eligible there. Web model inventory still describes the startup selection; it does not become a live, cross-profile picker. An exact scoped literal ID still takes precedence over effort splitting during eligible inference. If a different base ID is resolved, existing restrictions on both the requested selector and the resolved wire model still apply. Listing grants no model, tool, or workspace permission.

Ordinary Web Responses keep their startup binding and check policy each turn. `exec --print-only` does not run the suggestion. `edit --dry-run` previews a change; applying it still needs explicit approval. This does not expand Guardian, live model rebinding, child or swarm routes, or the installed web-agent runtime.

Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations outside the native subset, such as `srv://` routing, provider-local proxy bindings, structured model mappings, and credential references that need further resolution. The native subset accepts an ordinary literal proxy caller token and supported attribution tags; it can also use a supported absolute `file:///` token reference on HTTPS. Pinned-family inference on a named profile (for example a listed DeepSeek preset) still requires the SDK. Separate advertised protocol mounts do not qualify; an incompatible discovery response is a terminal error, not a handoff. The SDK does not make invalid or unauthorized configurations valid. Once native I/O starts, a discovery or scoped listing failure is terminal: no retry, SDK launch, direct request, or automatic `--stale` fallback.

## Verify offline

From the standalone source directory, pass absolute paths to the executables:

```sh
BLOOD=/absolute/path/to/B8r/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8Q=/absolute/path/to/B8q/term-llm

for test in tests/test_b8r_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8r_parity.py "$GO" go
python3 -B tests/b8r_parity.py "$B8Q" b8q
python3 -B tests/b8r_parity.py "$BLOOD" b8r
```

For an additional, **non-standalone** direct-route regression check, append `--installed-sdk` to either Blood parity command only when that executable already has its matching SDK sibling. This also exercises the original installed pair in place against a disposable direct endpoint; no helper is copied.

The standalone fixtures copy only the CLI into an empty private directory and use disposable state and numeric loopback peers. Go is a comparator, not a runtime dependency. The cold differential checks discovery followed by the selected mount’s model GET for IDs associated with Chat Completions, Responses, Gemini, and Messages. The five cold comparisons cover two profile names in JSON, a plain listing, conflicting constraints and discovery-only pins. Pinned Go and standalone B8r completed all five; standalone B8q stopped before provider HTTP in all five. The conflict case distinguishes Go’s local-allowlist precedence from the Blood intersection. These are listing checks, not tests of the corresponding inference protocols. Candidate parity mode keeps remaining SDK gaps separate from the evergreen tests. Offline checks do not certify any live proxy, service, account, or model availability.
