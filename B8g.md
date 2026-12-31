# B8g — reasoning effort for delegated OpenCode Go models

On Linux x86-64, standalone Blood `term-llm` can select catalog-advertised reasoning efforts for unpinned OpenCode Go models on the eligible delegated proxy route. The same route handles literal model IDs that end in an effort word. The plain-model routes for Chat Completions, Responses, Messages and Gemini are existing functionality. There are no new CLI flags, YAML fields or pinned model IDs.

## Select a model at startup

Use the existing OpenCode Go proxy configuration and `-p opencode-go:MODEL` with `ask` or `chat`, or set the selector as the provider's configured `model`. For example, if the scoped proxy lists `example-model` and its metadata advertises `high`, use `opencode-go:example-model-high`:

```sh
term-llm --config "$FIXTURE_CONFIG" ask --text --no-search --no-session \
  --tools none -p opencode-go:example-model-high 'Check the stream'
```

For an offline run, use a disposable configuration like this. The URL is the proxy root, not the inference mount or public metadata URL. Substitute only fixture values:

```yaml
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: example-model
    allowed_models: [example-model, example-model-high]
proxy:
  url: "http://127.0.0.1:PORT"
  token: "FIXTURE_PROXY_TOKEN"
  providers: [opencode-go]
```

For offline verification, set `OPENCODE_CATALOG_BASE_URL` to a separate disposable numeric loopback catalog peer. The CLI appends `/api.json` to the base URL, preserving any path prefix. Without the override, the metadata endpoint is `https://models.opencode.ai/api.json`.

### Literal IDs, variants and approval

- A full literal ID in the scoped `/models` response wins before an effort variant is considered. If `example-model-high` is itself listed, the CLI sends it as a literal ID, without inferring `high` from its name. If the literal is denied, the CLI does not reinterpret it as a different model.
- Otherwise the CLI recognizes `BASE-EFFORT` only when `BASE` is scoped-available and its matching public metadata advertises that effort. Scoped matching is case-insensitive. The public metadata key is the exact scoped ID. Like Go, a literal keeps the requested spelling on the wire; a variant uses the catalog spelling of the base and the normalized effort.
- Matching a model or effort is not permission to use it. Exact, applicable model and alias restrictions still apply; for a variant they must permit both the startup selector and the resolved wire model. A variant cannot elevate a denied base. A literal needs approval for only its own ID. The CLI does not strip another suffix from the resolved base, even when that base ends in an effort word. This can differ from the Go Chat adapter’s second suffix pass, which can change the base again. Do not relax an allowlist to force the native route.
- The existing pinned models and default selectors still take precedence. The initial run of ASCII letters, ignoring case, reserves the same 21 pinned families as B8f: `beam`, `cat`, `claude`, `crouton`, `deepseek`, `gemini`, `glm`, `gpt`, `grok`, `hungerg`, `hy`, `iceman`, `kimi`, `longcat`, `mimo`, `minimax`, `muse`, `qwen`, `space`, `step`, `subq`. An unrecognized model or variant in one of these families does not start native HTTP discovery, even when named in an allowlist.

## How the request is sent

The configured proxy and its discovery response select the inference mount. The CLI reads that mount's scoped availability and uses separate public metadata for protocol, effort and output-limit information. Public metadata cannot grant availability, approve a tool or redirect inference to a catalog-provided host or mount. The metadata GET carries no proxy or provider credentials, configured provider headers, private attribution, prompt or tool results. Approved tool follow-ups reuse the same resolved binding within a turn. After native I/O starts, lookup failures, request failures and cancellations do not start the SDK, retry the request or switch to direct inference.

The native route requires an actual scoped literal or a scoped base with an advertised effort. On a miss, Go can guess a known suffix and send Chat Completions instead, including for a model otherwise served on Responses. B8g stops before inference rather than making that switch. Native discovery, scoped and public documents are bounded at 1, 4 and 8 MiB respectively, with up to 4,096 availability rows and 256 entries per reasoning-options or effort-values array. Malformed selected metadata fails the request.

Go uses the first `effort` option, trimming and lowercasing its values and ignoring blanks and duplicates. If there is no `effort` option, the first `budget_tokens` option can advertise `high` and `max`. Its maximum falls back to 31,999 if absent, nonpositive or at least 32,000, and is further capped at one below a positive catalog output limit. If that leaves no positive budget, it advertises neither. `max` uses the resulting maximum; `high` is half that maximum rounded up, raised to the advertised minimum and capped at the maximum. For a 1,200–3,000 range and a 4,096-token output limit, `high` is 1,500 and `max` is 3,000.

| Protocol | Effort on the wire |
| --- | --- |
| Chat Completions | `reasoning_effort` |
| Responses | `reasoning.effort` with `summary: "auto"`; requests remain HTTP SSE with `store: false` |
| Messages | `output_config.effort` for a string effort, or `thinking` with `type: "enabled"` and `budget_tokens` for a budget-backed effort |
| Gemini | `generationConfig.thinkingConfig.thinkingBudget` for a budget-backed effort; otherwise `thinkingLevel` for `minimal`, `low`, `medium` and `high` (`xhigh` and `max` map to `HIGH`) |

A positive requested `--max-output-tokens` is capped at the positive catalog output limit. Ordinary delegated Messages defaults to the catalog output limit up to 32,000, or 32,000 without one, and keeps any thinking budget below its final `max_tokens`. If that leaves no positive thinking budget, the budget-backed selection emits no thinking or effort field. Gemini uses the catalog-derived thinking budget independently of the per-request output cap. Neither budget-backed Messages nor budget-backed Gemini also sends a string effort.

## What remains on the SDK path

Keep the matching `term-llm-provider-sdk` sibling for existing supported settings and modes outside the standalone subset. Examples include the special `fast` selector, named provider aliases, provider-specific proxy settings, tagged proxy or `srv://` routing, configured model mappings and proxy token references such as `file:///` rather than a literal token. The canonical `opencode-go` proxy allowlist and the existing proxy-all form without an `opencode-go` direct exception are unchanged; `proxy.providers: []` does not delegate it. Direct OpenCode Go paths are unchanged. This work does not add an unpinned default public API route. A missing or unsupported effort on an already-active binding is not a reason to fall back. Installing the SDK does not make a denied configuration eligible.

The same route can be used by eligible shared callers within their existing permissions. `exec --print-only` does not execute generated commands, and `edit --dry-run` only previews a diff; applying an edit still requires explicit approval. Ordinary Web Responses (`POST /ui/v1/responses`) uses the server's startup selection and rechecks policy each turn. It does not allow the client to select another model or grant tools. Inbound `/ui/v1/chat/completions`, the installed web-agent runtime, Guardian, child and swarm runs, attached steering and `/model` live rebinding retain their previous limits.

## Verify offline

From the standalone source directory, pass each test the absolute path to the CLI. The standalone fixtures physically copy only the CLI into an empty private directory; they use disposable homes, workspaces and synthetic numeric loopback peers. Do not use an operator profile or a real account.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_a12_nohelper.py tests/test_a13_typo.py \
  tests/test_a14_negative.py tests/test_a15_negative.py tests/test_a16_negative.py \
  tests/test_b8f_*.py tests/test_b8g_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done

GO=/absolute/path/to/pinned/go/term-llm
B8F=/absolute/path/to/accepted/B8f/term-llm
python3 -B tests/b8g_parity.py "$GO" go
python3 -B tests/b8g_parity.py "$B8F" b8f
python3 -B tests/b8g_parity.py "$BLOOD" b8g
```

The differential checks actual streamed replies and request fields for the four protocols, including normalized or mixed-case selectors, output and thinking caps, and literal-ID precedence. The `b8g` mode also checks this release's SDK boundaries; the reusable tests focus on permissions, binding reuse and safe failure without replay. All seven plain-selector cases (three custom-base and four delegated) passed on accepted B8f; they are controls, not new support. With `-high`, the pinned Go executable streamed all four delegated cases, using the effort fields for Chat Completions and Responses and a 1,500-token thinking budget for Messages and Gemini. Standalone B8f reported the missing SDK and made no HTTP requests in all four `-high` cases. B8g streamed all four `-high` cases with those same fields and retained all seven plain controls. The 16-case comparison also passed on B8g and pinned Go, including the unchanged plain control. These are offline transport and policy checks; they do not certify a live service, account or model's availability.
