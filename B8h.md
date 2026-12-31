# B8h — Grok Responses through an authorized proxy

On Linux x86-64, standalone Blood `term-llm` can use a plain Grok model selected at startup through an already authorized term-llm v2 proxy. The proxy must advertise an inference provider named `grok` with a bound `grok` profile. This is the Grok subscription provider, not `grok-bin`, `xai`, or an OpenAI-compatible endpoint. No new CLI flags, YAML fields, login steps, or permissions are required.

## Select a model at startup

Keep the same working proxy configuration and model restrictions as the Go CLI. For example, an isolated loopback fixture can use the following shape. `PROXY_ROOT` is the proxy root, not an inference mount or a URL ending in `/responses`.

```yaml
default_provider: grok
provider_discovery: config
providers:
  grok:
    model: grok-4.6
    allowed_models: [grok-4.6]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_TOKEN"
  providers: [grok]
```

With that configuration in a disposable fixture file:

```sh
term-llm --config "$FIXTURE_CONFIG" ask --text --no-search --no-session \
  --tools none -p grok:grok-4.6 'Check the stream'
term-llm --config "$FIXTURE_CONFIG" models -p grok --json
```

Use the same `-p grok:MODEL` selection at `chat` startup. A model name here is a wire ID, not evidence of live availability or entitlement. Local model restrictions and the proxy's restrictions still apply. Listing a model does not grant permission to use it. Delegated `models` is unchanged: it reads the bound mount's `/models` and returns permitted Responses-compatible IDs. A plain inference selection does not need to run `models` first.

## How the request is sent

The CLI uses the scoped proxy token for `GET /_proxy/client/v2/providers`, then posts to `/responses` under the matching advertised mount, on the same proxy. It does not look up a public catalog or send the request to a local provider override. The proxy owns the upstream account and authentication; this native path does not read local Grok login state or start an OAuth flow. Invalid or disallowed discovery does not reach inference. Once native I/O has been attempted, failures and cancellation do not start the SDK, replay the failed request, or switch routes.

As in the pinned Go client, Grok uses streamed HTTP Responses with `store: false`, low text verbosity, and a request for encrypted reasoning content. Requests carry Grok compatibility metadata and proxy-scoped client attribution, not a local account ID. Blood generates an opaque session identifier for the turn and reuses it across that turn's approved tool rounds; it does not forward a local session ID. A tool follow-up is a new request on the authorized binding, not a retry: it carries the function call and its paired `function_call_output` in the input rather than depending on `previous_response_id`. Tools still need the caller's existing policy and any required approval.

`ask --json` keeps the existing text, usage and completion events. A positive `--max-output-tokens` is capped using the pinned Go generic Grok limits (for example, 64,000 for `grok-4.6`). Unlike Go, the CLI does not consult a persistent Grok model cache for inference. It does not reuse a previous user turn’s authorization. Within a turn, encrypted reasoning preceding a completed call can be returned privately on the same binding with that call’s ID and status. The client rebuilds verified call arguments and the real local receipt; it does not persist or blindly replay arbitrary provider output. Incomplete or refused tool batches fail instead of dispatching partial calls.

## Other callers and remaining SDK dependencies

- `exec --print-only -n 1 -p grok:grok-4.6` prints a command suggestion without executing it. `edit --dry-run -p grok:grok-4.6 -f FILE` previews an edit; applying a change still requires explicit approval.
- Ordinary `serve web -p grok:grok-4.6` uses the startup selection for `POST /ui/v1/responses` and rechecks policy on each turn. A client cannot use a request to change the selected provider or grant tools. The frontend, the separate inbound `/ui/v1/chat/completions` endpoint, and the installed web-agent runtime are unchanged.
- Keep the matching `term-llm-provider-sdk` sibling for supported configurations outside this native subset, such as direct Grok subscription inference, named Grok aliases, and reasoning-variant selectors such as `grok-4.6-high`. The standalone path requires the canonical provider block and a literal token on an untagged global proxy that selects Grok. Local `allowed_models` remains exact. Static local endpoint, key and header overrides do not travel to the proxy. Tagged or per-provider proxy settings, file/secret token references, `fast`, model mappings and provider-specific reasoning settings remain outside this path. The suffixes `-none`, `-minimal`, `-low`, `-medium`, `-high`, `-xhigh` and `-max` on the configured or requested ID are reserved for SDK resolution, even if they could be literal. Direct login and OAuth management are not part of the native route. Provider selection and allowlists are not changed to make an ineligible request work; installing the SDK does not grant access. Grok Build CLI (`grok-bin`) is unchanged.
- After discovery, a selected provider config may supply `type`, `allowed_models` and a matching `model`; more complex discovered settings fail closed rather than falling back. Discovery is limited to 1 MiB, streams and replay metadata to 8 MiB each, and tool replay to 1,024 call records per turn (output indexes 0–1,023).
- The startup route does not extend Guardian review or `/model` live rebinding. Start a new session to select this route; existing reviewer, child, swarm and steering policies are unchanged.

## Verify offline

From the standalone source directory, pass absolute executable paths. Fixtures copy only the CLI into a fresh private directory and run it with a disposable home and workspace, against synthetic numeric loopback peers. The Go executable is a test reference, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8h/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8G=/absolute/path/to/B8g/term-llm

for test in tests/test_a34_groklist.py tests/test_b8h_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8h_parity.py "$GO" go
python3 -B tests/b8h_parity.py "$B8G" b8g
python3 -B tests/b8h_parity.py "$BLOOD" b8h
```

With the same plain selector and scoped config, pinned Go streamed the fixture reply after authorized discovery and one POST to the custom Grok mount; standalone B8g exited before any HTTP request because it needed the SDK. B8h produced the same plain result. Go and B8h also passed a paired read with a real file slice and encrypted reasoning replay. Go additionally offers `manage_workspace`; the comparison grants only the disposable workspace for that session through its prompt. Blood keeps its existing workspace-limited `read_file` selection. The other checks cover shared caller permissions and failures without fallback. These are offline transport and policy checks. They do not certify a live proxy, account, service, or model's availability.
