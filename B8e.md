# B8e — direct OpenCode Go Responses and Gemini for unpinned models

On Linux x86-64, the standalone Blood `term-llm` can stream two more protocols for unpinned `opencode-go` model IDs on an explicitly configured custom API base. It uses Go’s case-insensitive prefix rules, not new entries in the pinned model table. Existing pinned routes, ordinary unpinned Chat Completions and `models -p opencode-go` are unchanged. There are no new CLI options, YAML settings, credentials or permissions.

## Select a model at launch

Use the canonical `opencode-go` provider (`type: opencode-go` or omitted). Set `base_url` to the API root, not to an operation URL. The custom root must be outside `opencode.ai` and its subdomains, use HTTPS or plain HTTP on numeric loopback, and contain no user information, query or fragment. This route supports the existing `type`, `enabled`, `base_url`, `api_key`, `credentials` (API key), `headers` (safe literal extras), `model`, `fast_model` and `allowed_models` settings. A configured literal API key takes precedence over `OPENCODE_API_KEY`; configured headers cannot override managed headers.

For a disposable loopback fixture, let `FIXTURE_CONFIG` point to its synthetic config and `MODEL` be the fixture’s unpinned `muse-spark-*` or `gemini-*` ID. Select the model with the existing `-p` argument:

```sh
term-llm --config "$FIXTURE_CONFIG" ask --text --no-search --no-session \
  --tools none -p "opencode-go:$MODEL" check
```

The first request is `GET /v1/models` when the configured root ends in `/v1`. After model checks pass, the CLI sends the prompt in one streaming POST on that same base:

| Unpinned selector prefix | POST for a `/v1` base |
| --- | --- |
| `muse-spark-` | `/v1/responses` over HTTP, with `stream: true` and `store: false` |
| `gemini-` | `/v1/models/{model}:streamGenerateContent?alt=sse`, with the wire model encoded as a path segment |
| Neither prefix | `/v1/chat/completions` (unchanged) |

The direct lookup and inference send `Authorization: Bearer` with the provider key, plus `x-opencode-client` and `x-opencode-session`. Responses also sends the `session_id` routing header; Gemini sends `x-goog-api-key` on its POST, not on the lookup. There is no request to a public metadata catalog or a proxy on this direct path. Responses does not rely on server-side conversation state; Gemini uses the existing portable tool loop, not native Google grounding.

## Model resolution and permissions

- The bound `/models` response is an availability list, not a source of protocol, pricing, limits or reasoning metadata. Prefix routing is based on the selected ID before effort splitting. A case-insensitive full match on a trimmed catalog ID is literal, even if it ends in `-max`; the CLI preserves the selector’s spelling on the wire.
- A valid list may omit the requested ID. On a miss, a single trailing `none`, `minimal`, `low`, `medium`, `high`, `xhigh` or `max` is interpreted as effort, as in Go. If there is no recognized suffix, the ID is sent unchanged. Responses passes the resolved effort to its reasoning field; Gemini maps it to a thinking level (`high`, `xhigh` and `max` map to `HIGH`; `none` omits the level).
- A catalog listing is not authorization. The original selector and the resulting wire ID must pass the applicable provider and built-in agent allowlists. `allowed_models` is exact and case-sensitive. Approved tool follow-ups reuse the resolved binding and recheck policy; they do not fetch the catalog again. A separate Web turn resolves against the startup config again.
- A failed, malformed or oversized catalog lookup is terminal. The native limits are 4 MiB and 4,096 rows. Unlike Go, this route does not infer a protocol after a catalog failure. Cancellation, HTTP and stream errors do not trigger a retry, an SDK launch or a route switch after native I/O begins.

This is a foreground launch-time route. `chat` can select it at startup, but `/model` rebinding, Guardian reviewers, child and swarm runs, and attached steering retain their existing routing and restrictions. `exec --print-only` prints a suggestion without running it, and `edit --dry-run` previews without writing. Applying an edit still requires explicit approval. The startup-pinned `serve web` route can be used by ordinary Web Responses (`POST /ui/v1/responses`), with per-turn policy; a client cannot use it to switch providers or grant itself tools. The new outbound protocols do not add support to the separate inbound `/ui/v1/chat/completions` endpoint or the installed web-agent runtime. A permitted tool result can be sent to the selected endpoint; choosing a model does not grant a tool or bypass approval.

## When the SDK is still needed

Keep the matching `term-llm-provider-sdk` beside the CLI for supported configurations outside this direct subset. The new path is not attempted for the public default base, the special `fast` selector, named provider aliases, settings requiring SDK credential or route resolution, ambiguous pinned spellings, or stacked effort suffixes. A different configured provider type still uses its own adapter. An exact `url` and settings such as `models` or `model_map` are outside this native subset; the SDK does not make an invalid or disallowed configuration valid.

Active proxy configurations, even ones that exempt `opencode-go`, and provider-specific proxy bindings retain their existing paths. In particular, catalog-driven unpinned delegated Chat Completions, Responses, Gemini and Messages still need the SDK. An inactive `proxy.providers: []` is different. Do not change proxy selection, weaken policy or remove required settings to force native routing.

## Verify offline

From the standalone source directory, supply absolute executable paths. Each standalone test physically copies only the CLI to an empty private directory and supplies a fresh home, workspace and synthetic loopback peer. The tests point the optional metadata origin at loopback and do not forward requests to external hosts. Do not use an operator profile or a real provider account.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b8e_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done

GO=/absolute/path/to/pinned/go/term-llm
B8D=/absolute/path/to/accepted/B8d/term-llm
python3 -B tests/b8e_parity.py "$GO" go
python3 -B tests/b8e_parity.py "$B8D" b8d
python3 -B tests/b8e_parity.py "$BLOOD" b8e
```

The reusable tests check real workspace reads and paired tool results, terminal errors and cancellation, print-only `exec`, explicit `edit` approval and per-turn Web policy. The `b8e` parity mode checks the remaining SDK-only cases and live-switch restrictions without making those temporary gaps permanent requirements for future releases.

In the loopback comparison, both pinned Go and standalone B8e completed the Gemini stream in one POST after discovery. Both sent the result of a real `read_file` call in the second Responses POST without repeating discovery, and returned the expected final text. Go prompted for session-only workspace access; Blood used its explicitly selected, working-directory-confined read tool. The standalone B8d control reported the missing SDK before any HTTP request for either model. This compares routing, relevant headers and request fields, tool results and streamed replies, not identical prompts or complete tool catalogs. It does not certify a public service, a real account or the availability of any particular model.
