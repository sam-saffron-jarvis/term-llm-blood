# B8c — native direct OpenCode Zen

On Linux x86-64, the Blood `term-llm` executable can stream foreground Zen `ask` and `chat` turns and list live models from a supported direct Zen configuration without `term-llm-provider-sdk`. Existing `exec`, `edit`, and ordinary Web Responses callers share the same Chat Completions adapter. It does not replace the SDK for the whole CLI, change the YAML schema, or migrate configuration, approvals, or session data.

## Try it with a disposable configuration

Use an isolated home and workspace and a synthetic Chat Completions peer on numeric loopback. For example, with a fixture listening on port `19001`, put this in a private fixture config file:

```yaml
default_provider: zen
provider_discovery: config
providers:
  zen:
    api_key: synthetic-zen
    base_url: http://127.0.0.1:19001/custom/zen
    model: deepseek-v4-flash
```

`base_url` is the API root, not the full operation URL. A custom native base uses HTTPS or, for plain HTTP, a numeric loopback address; use a URL without user info, query, or fragment. With this config, direct inference sends `POST /custom/zen/chat/completions` with `stream: true` and reads the SSE response. Model discovery sends `GET /custom/zen/models`. Both use the configured direct bearer credential. Use only the fixture key shown here in this example; do not put live credentials in commands or test output. The fixtures in the verification section start the server and configure a disposable environment for you.

```sh
export TERM_LLM_SKIP_UPDATE_CHECK=1
/absolute/path/to/term-llm --config /absolute/private/fixture.yaml \
  ask --text --no-search --no-session --tools none -p zen:deepseek-v4-flash check
/absolute/path/to/term-llm --config /absolute/private/fixture.yaml \
  models -p zen --json
```

You can keep the existing config for this direct use case. Do not remove a proxy selection or loosen an allowlist to make a request use the native path; that changes where data goes or what is permitted. Direct routing gives the selected peer the prompt and any approved tool results, not the proxy. Native tool follow-up reuses the existing tool and approval machinery: when an allowed tool runs, its result is sent as a `role: tool` message paired with the original `tool_call_id`. Selecting Zen does not enable or approve any tool.

## Other callers of the same transport

A supported direct Zen configuration also works when another command already permits that provider. Selecting Zen does not change the command's authority:

- `exec --print-only -n 1 -p zen:deepseek-v4-flash` with a prompt requests a `suggest_commands` result and prints the selected suggestion. The fixture checks that no command runs. Execution still requires the existing interactive or explicitly authorized path; noninteractive execution without authorization is rejected before provider I/O. No command execution was tested or enabled here.
- `edit --dry-run --no-session -p zen:deepseek-v4-flash -f FILE` with an edit request previews a diff without changing the target. Interactive single-file editing still requires an explicit decision after the diff is displayed. The standalone test checks decline and approval in a real terminal against a disposable file, as well as rejection of an unexpected tool call.
- Ordinary `serve web -p zen:deepseek-v4-flash` uses a startup-pinned model for **Web Responses**. The test uses a synthetic bearer and JSON `POST /ui/v1/responses` with `stream: true`, receiving Server-Sent Events, not a WebSocket. Direct Zen retains the startup configuration across turns and rechecks policy on each one. A Web client cannot switch the provider or model or enable tools. Use canonical model IDs at Web startup: an inline selector must itself be a valid allowed ID, and a normalized alias must also pass the wire-model check.

This does **not** add Zen to the separate stateless `/ui/v1/chat/completions` server endpoint (including `serve api`) or the installed web-agent tool runtime. Those paths retain their own loopback Ollama restrictions. The CLI's outbound Chat Completions adapter and the server's inbound Chat Completions API are different paths.

## Models and route boundaries

- The SDK-free route is for the provider named `zen`, with `type: zen` or no explicit `type`. Without a `base_url` it uses `https://opencode.ai/zen/v1`; use a disposable custom base for testing, not that public endpoint. Direct Zen takes a supported literal `api_key` or, when unset, `ZEN_API_KEY`. Use `base_url`, not `url`, to select a custom API root.
- The direct provider block recognizes `type`, `enabled`, `base_url`, `api_key`, `credentials` (API key), `headers` (safe literal extras), `model`, `fast_model`, `models` (simple identifier strings), and `allowed_models` (exact, case-sensitive IDs). A configured key takes precedence over the environment. The native endpoint and header guards reject unsafe URLs and managed header overrides. Other settings, such as `url`, structured model entries and environment references in YAML, keep the previous SDK/validation path. So do configured keys that look like implicit YAML scalars, including strings beginning with a digit. This does not make an invalid configuration usable.
- Use a direct configuration with no proxy route, or an already validated exclusion (`proxy.providers: []` or an exact `zen` exception under `proxy.direct`). An active nonempty proxy allowlist is not treated as proof of direct routing even if the local name is absent. Discovery or the SDK still handles uncertain ownership.
- `bigpickle`, `big_pickle`, and `big pickle` are Go's case-insensitive aliases for `big-pickle`. The shared CLI model selector normalizes the alias before checking an applicable `allowed_models` list; use the canonical `big-pickle` in YAML. Quote a space-containing CLI selector, for example `-p 'zen:Big Pickle'`. The catalog filter is separate from inference authorization: a listed ID is not a grant, and a filtered ID is not an inference denylist.
- Direct live `models` emits IDs, e.g. `[{"id":"deepseek-v4-flash"}]` in JSON mode. IDs matching Big Pickle or ending in `-free` are filtered case-insensitively; only IDs actually returned by the peer and permitted by a configured `allowed_models` list are shown. Duplicates are discarded in first-seen order. The listing does not attest to price or availability. Native listings do not consult external metadata services, including for custom bases. No prices, context limits, or reasoning metadata are reported by the direct live listing. The raw response is bounded to 8 MiB and rendered output to less than 4 MiB. Compare the filtered IDs rather than the Go JSON byte-for-byte: Go's custom-base JSON can include zero-value price placeholders.
- On the Blood CLI, `models -p zen --refresh` requests a live list just like plain `models -p zen`. `models -p zen --stale` keeps the existing local/configured listing; it does not query the models endpoint or verify availability. These Zen flag behaviors are not promises of Go CLI parity.
- Delegated Zen still uses the existing proxy discovery path, proxy credential and advertised mount, not the direct base or bearer. Local and proxy model restrictions still apply as before. If native I/O fails, the command reports the failure rather than retrying, starting an SDK adapter, or switching to the proxy.
- The matching `term-llm-provider-sdk` sibling is still needed for supported configurations outside this subset, for example named `type: zen` entries and SDK-only credential references. Use only the companion shipped for this executable, installed beside it. Do not drop configuration settings to force native selection. A disabled, disallowed, or invalid configuration is not made eligible by installing that sibling. B8c does not expand live provider rebinding or change Guardian policy. Start a new session to use direct Zen rather than switching into it with `/model`. A direct Zen reviewer still needs the SDK. A different configured reviewer remains separate from the foreground Zen request.

## Verify without contacting a provider

Run the B8c tests from the standalone source directory with the absolute path of the candidate CLI. Each standalone fixture copies only that CLI into its own empty private directory and uses disposable loopback services and synthetic configuration. Do not point any test at an operator home or store.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b8c_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

`tests/test_b8c_shared.py` covers print-only exec, isolated edit review and authenticated multi-turn Web Responses. The round-trip fixture exercises a real `read_file` on a synthetic workspace file and checks the paired result and final reply. A PTY chat fixture verifies that a separate Guardian denial prevents a write, that Zen receives the denial receipt, and that an unsupported live switch back to direct Zen leaves the active route intact. The controls distinguish direct and proxy credentials and check that a refused or failed route does not replay the request on another route.

For the separate positive differential, use the pinned Go executable as a test oracle only and the accepted B8b CLI as the negative control:

```sh
GO=/absolute/path/to/pinned/go/term-llm
B8B=/absolute/path/to/accepted/B8b/term-llm
python3 -B tests/b8c_parity.py "$GO" go
python3 -B tests/b8c_parity.py "$B8B" b8b
python3 -B tests/b8c_parity.py "$BLOOD" b8c
```

The baseline `ask --text -p zen:deepseek-v4-flash check` and `models -p zen --json` succeeded with the pinned Go CLI, with one authorized request to the respective custom endpoint for each command. Go filtered the free IDs, and a separate ask with the quoted Big Pickle alias sent `big-pickle` on the wire. Accepted B8b, copied alone, failed both baseline commands before making any request and rejected the spaced alias before I/O. B8c passed the same positive cases as the Go comparator. The differential compares the streamed text and the offered IDs, and separately checks that B8c JSON includes no price fields. These offline checks exercise the transport and CLI policy; they do not certify the public Zen service, a real account, or tool support by any named model.
