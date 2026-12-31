# B8m — scoped Grok reasoning effort selectors

On Linux x86-64, standalone Blood `term-llm` accepts effort-suffixed Grok model selectors on its existing authorized v2 proxy route. This is the canonical `grok` subscription provider using HTTP Responses, not `grok-bin`, `xai`, or a direct account connection. There are no new flags, YAML fields, or permissions.

## Select a model at startup

Use the same Go-compatible proxy configuration and model restrictions. `PROXY_ROOT` and `SCOPED_PROXY_TOKEN` below stand for the existing authorized proxy root and caller token, not an inference mount or an endpoint ending in `/responses`. The example assumes both IDs are already permitted in each applicable model restriction. It does not imply live model availability.

```yaml
default_provider: grok
provider_discovery: config
providers:
  grok:
    model: grok-4.6
    allowed_models: [grok-4.6, grok-4.6-high]
proxy:
  url: "PROXY_ROOT"
  token: "SCOPED_PROXY_TOKEN"
  providers: [grok]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none --max-output-tokens 90000 -p grok:grok-4.6-high 'Check the stream'
term-llm --config "$CONFIG" models -p grok --json
```

`-p grok:MODEL` also selects the startup model for terminal chat. To use the same selector by default, put it in `providers.grok.model`. An explicit plain `-p grok:MODEL` selection takes precedence over a suffixed default. Local and agent restrictions and the selected proxy provider's restrictions are still exact. When the selector resolves to a different wire ID, both IDs must be permitted by each applicable restriction; being allowed to request a variant does not grant access to its base. The catalog describes capabilities, not permissions. `models` still lists permitted Responses-compatible IDs advertised by the binding; it does not invent variant IDs. Go can additionally show derived variants and capability metadata; the standalone listing stays an ID projection. A list of scalar names in `providers.grok.models` is not a grant.

## How the selector resolves

Native inference first checks `GET /_proxy/client/v2/providers`. For a selection with a recognized effort suffix it reads `/models` on the advertised Grok mount using the same scoped token. It uses Responses records from `data` (or `models` if `data` is absent or empty), with `model` taking precedence over `id`. It streams inference only to `/responses` on that binding, with `store: false`. Plain Grok selections do not add a catalog request. Neither a public catalog nor a local Grok login can supply this binding. Unlike pinned Go, standalone Blood stops if the required catalog request fails or returns an invalid catalog; it does not continue with static resolution after a failed lookup. The inference catalog lookup has a two-second timeout within the request deadline, a 1 MiB limit and at most 128 records. Discovery may advertise `type`, `allowed_models` and a `model` matching the selection or its resolved wire ID; more complex discovered settings fail closed.

For the built-in model names, the pinned Go CLI treats `low`, `medium`, `high`, and `xhigh` as `grok-4.6` efforts and `low`, `medium`, and `high` as `grok-4.5` efforts. This check uses the last slash-separated part of the base ID (ignoring case) and preserves the full wire ID. Those built-in selectors resolve to the base even if the mount publishes the suffixed ID. For other selectors, an exact Responses ID in the catalog takes precedence over suffix splitting. Otherwise, a matching base that advertises the effort resolves to that base; if no supported match exists, the selector stays literal. The Grok effort values are `low`, `medium`, `high`, and `xhigh`; `none`, `minimal`, and `max` are recognized suffixes for lookup, not Grok reasoning values. Effort suffixes themselves are lower-case. A split request sends `reasoning.effort` and `reasoning.summary: "auto"`. A literal ID does not acquire reasoning settings just because of its spelling.

A positive `--max-output-tokens` is capped using the matched wire model's positive catalog `max_completion_tokens`, when available. Otherwise the existing generic model cap applies, for example 64,000 for `grok-4.6`. The cap limits the requested budget; it does not raise it. An omitted budget stays omitted. Standalone Grok does not read or write a persistent model cache for inference.

## Shared callers and SDK limits

- `exec --print-only -p grok:MODEL` only prints a suggestion. `edit --dry-run -p grok:MODEL -f FILE` previews an edit; applying it still requires explicit approval. A routing or model change does not grant tools.
- Ordinary `serve web -p grok:MODEL` uses the startup selection for `/ui/v1/responses` and checks policy each turn. A request cannot rebind the provider or grant tools. The separate inbound `/ui/v1/chat/completions` route and installed web-agent runtime are unchanged.
- This does not extend live `/model` rebinding, Guardian review, child or swarm routes, or attached steering. Start a new session to choose the startup route. Within a turn, approved tool continuations use that turn's binding; a later turn does not inherit authorization.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations outside the native subset: direct Grok subscription and OAuth, named Grok profiles, tagged or per-provider proxy settings, token references, `fast`, structured model mappings, and provider-specific reasoning settings. This native route uses the canonical provider block and a literal scoped token on an untagged global proxy that selects Grok. Static local endpoint, key and header overrides are not sent to the proxy. The Grok Build CLI companion is unchanged. The SDK does not bypass any policy or make an invalid route valid. Neither authorization failure nor an attempted native request triggers an SDK retry or a switch to a different route.

## Verify offline

Run from the source directory with absolute executable paths. The fixtures physically copy only the CLI into an empty private directory and use disposable homes and workspaces and synthetic numeric loopback peers. Pinned Go is a test comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8m/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8L=/absolute/path/to/B8l/term-llm

for test in tests/test_b8m_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8m_parity.py "$GO" go
python3 -B tests/b8m_parity.py "$B8L" b8l
python3 -B tests/b8m_parity.py "$BLOOD" b8m
```

In the paired offline check, pinned Go resolved `grok-4.6-low` and `grok-4.6-high` after discovery and a scoped `/models` request. Standalone B8l needed the SDK for those selections and sent no provider HTTP. Standalone B8m streamed both replies with the same wire model, effort and summary as Go. The differential also checks catalog caps, a non-built-in literal ID, and an authorized file read with an in-turn follow-up. Candidate mode checks the remaining SDK limits and requires a denied base to stop before inference; pinned Go reaches the fixture's Responses endpoint in that comparison, where the proxy rejects it. The standalone scripts cover shared caller policy, an independent Guardian denial with a paired tool receipt, and terminal failures without fallback. These checks do not certify any live service, proxy, account, or model.
