# B8d — direct OpenCode Go Chat Completions for unpinned models

On Linux x86-64, the standalone Blood `term-llm` can stream Chat Completions for ordinary, unpinned `opencode-go` model IDs on a supported **direct, explicitly configured custom API base**. This does not extend the pinned protocol table. Existing pinned routes and `models -p opencode-go` retain their prior behavior. No new CLI options, YAML settings, credentials, or tool permissions are introduced.

## Try it with a loopback fixture

In a disposable home and workspace, point `base_url` at a synthetic peer's API root, not at the operation URL. For a peer serving `/v1` on numeric loopback, a private fixture config has this shape (replace `PORT` and `FIXTURE_KEY` with values from the fixture):

```yaml
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    base_url: "http://127.0.0.1:PORT/v1"
    api_key: "FIXTURE_KEY"
    model: future-fixture-44
    allowed_models: [future-fixture-44]
```

```sh
term-llm --config "$FIXTURE_CONFIG" ask --text --no-search --no-session \
  --tools none -p opencode-go:future-fixture-44 check
```

The first request is `GET /v1/models`; the conversation is not sent until the binding and model policy checks pass. The next request is `POST /v1/chat/completions` with `stream: true`, and the client reads Server-Sent Events. Approved tool follow-ups within that turn reuse the resolved model rather than looking it up again. Both operations use the same direct endpoint scope and bearer credential, not a proxy token. The tests below provide the peer and disposable configuration; no live service or operator profile is needed.

### Supported direct configuration

Use the canonical `opencode-go` provider, with `type: opencode-go` or the type omitted. This route recognizes only `type`, `enabled`, `base_url`, `api_key`, `credentials` (API key), `headers` (safe literal extras), `model`, `fast_model` and `allowed_models`. The root must be explicit and custom, outside `opencode.ai` and its subdomains. Native URL validation requires HTTPS or plain HTTP on numeric loopback, without user information, queries or fragments. Use a private synthetic peer for the example above.

A configured literal key takes precedence over `OPENCODE_API_KEY`; keep any test value synthetic. The SDK handles YAML credential references and ambiguous scalar spellings, including configured keys beginning with a digit. Managed HTTP headers cannot be overridden. Additional settings such as `url`, `models` or `model_map` are outside this new route. An unsupported setting does not become valid by installing the SDK.

## How the model is resolved

- The provider uses the bound `/models` response as an availability list, not as a source of protocol, price, context-window or reasoning metadata. It neither requests nor trusts external catalog metadata for this direct custom-base route. This follows the pinned Go comparator's custom-base behavior.
- A case-insensitive hit on a trimmed catalog ID matches the full model ID but preserves the selector spelling on the wire. In particular, a listed ID ending in `-max` is a literal model ID, not a request for extra reasoning. A model can match the catalog and still be disallowed: a catalog listing does not grant access, and `allowed_models` is exact and case-sensitive.
- A valid catalog response that does not list an ordinary model is not the same as failed discovery. Go defaults an unlisted ordinary ID to Chat Completions and can interpret a recognized trailing effort suffix instead of sending it as part of the ID. B8d supports a single known suffix (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`) and checks local model policy against both the original selector and the resulting wire ID. The original case of the effort is preserved. If the provider or an applicable built-in agent allowlist excludes the resulting wire ID, there is no POST. For example, `Future-Fixture-44-Max` is sent literally when the list contains `future-fixture-44-max`. If it lists only the base, the same selection sends `Future-Fixture-44` with effort `Max`, provided both IDs are authorized.
- Failed, malformed, or oversized catalog responses stop the native request. The lookup is limited to 4 MiB and 4,096 rows. Go can default to inference even after a catalog failure; this native path deliberately does not. Once native I/O has started, it never launches the SDK, retries the operation, or switches to a proxy on failure.

## What still needs the SDK

Use the matching `term-llm-provider-sdk` sibling, installed beside the CLI, for supported cases outside this subset. B8d does not attempt its native lookup in these cases; existing adapters and validation still apply:

- The default public base, the special `fast` selector, named provider aliases, an entry with a different configured provider type, and settings that need SDK credential or route resolution. A configured upstream continues to use its own adapter.
- Active proxy configurations, including ones that explicitly exempt `opencode-go` from delegation, or any provider-specific proxy binding. An inactive proxy (`proxy.providers: []`) is different. Do not change proxy selection or loosen an allowlist to obtain native routing.
- Unpinned `gemini-*` and `muse-spark-*`: Go can send these to Gemini and Responses respectively, not to ordinary Chat Completions. B8d also leaves ambiguous pinned-model spellings and stacked effort suffixes on the existing path.

Existing pinned Chat, Gemini, Responses and Messages behavior is unchanged. For an eligible direct launch, the CLI keeps a successful model decision in memory for that binding, not in a persistent catalog. A fresh command or separate Web turn resolves again. This is not a general replacement for Go’s catalog cache.

This is not a new Guardian reviewer route or permission to switch a running chat into it with `/model`. Select the provider and model when starting the command. Existing tool approvals and workspace boundaries still apply: a permitted tool result can be sent to the selected endpoint; selecting a model does not grant the tool or bypass approval.

Other callers can use this route only within their existing permissions:

- `chat -p opencode-go:future-fixture-44` selects the model at launch. It does not grant extra tools or expand `/model` rebinding.
- `exec --print-only -n 1 -p opencode-go:future-fixture-44` can request and print a suggestion without running it. `edit --dry-run -p opencode-go:future-fixture-44 -f FILE` can preview an edit without writing the file.
- `serve web -p opencode-go:future-fixture-44` can use the startup-pinned route for ordinary Web Responses (`POST /ui/v1/responses`). Separate Web turns resolve against the startup config, not later on-disk edits. Clients cannot switch the provider or enable tools through this endpoint. The outbound Chat Completions transport adds no provider support to the separate inbound `/ui/v1/chat/completions` endpoint or the installed web-agent runtime.

## Verify without contacting a provider

Run from the standalone source directory with the absolute path of the candidate executable. The standalone fixtures copy only the CLI into an empty private directory and use a fresh home, disposable workspace and synthetic loopback peer.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b8d_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The journey fixture checks a real workspace `read_file` and the paired tool result on the second POST, even after the peer changes its catalog. A fresh ask sees the changed list and applies the unlisted-model suffix rule. The controls check pre-request policy refusals, a wire-ID refusal after lookup, terminal HTTP and stream failures, and a denied write. They also check routing independently of feature availability: Gemini and Muse Spark must not use ordinary Chat; delegated requests must never use the direct base or key. A request that starts I/O must complete the expected protocol and return the fixture answer, with no extra requests. All fixtures pin the optional metadata origin to numeric loopback. The configuration fixture checks credential and header scope, lookup limits and cancellation before POST. The PTY fixture checks a separate Guardian denial, agent policy on a shortened model, and live-switch boundaries. The shared caller fixture checks print-only `exec`, an `edit` preview, and authenticated Web Responses retaining committed history across a failed lookup and a changed on-disk config.

**B8d acceptance also requires the following triplet.** Use the pinned Go executable as the test oracle, the accepted B8c CLI as the negative control, and the exact B8d candidate for the last command:

```sh
GO=/absolute/path/to/pinned/go/term-llm
B8C=/absolute/path/to/accepted/B8c/term-llm
python3 -B tests/b8d_parity.py "$GO" go
python3 -B tests/b8d_parity.py "$B8C" b8c
python3 -B tests/b8d_parity.py "$BLOOD" b8d
```

The `b8d` branch alone checks this version’s unsupported configurations and `/model` boundaries. It requires the missing-adapter diagnostic and zero HTTP for 14 standalone controls and six deferred probes (direct Gemini and Responses, plus four scoped protocols). These are B8d acceptance checks, not requirements that future versions lack those features. Use the reusable `test_b8d_*.py` suite for ongoing regressions.

Both the pinned Go baseline and standalone B8d issued `GET /v1/models` and then `POST /v1/chat/completions` and streamed the fixture reply for both the ordinary ID and a mixed-case literal `-Max` ID. The CLI-only B8c baseline needed the SDK and made no request in either case. These loopback checks exercise request routing and policy; they do not certify a public service, a real account, or availability of any model outside the fixture.
