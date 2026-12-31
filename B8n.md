# B8n — scoped proxy tags for Grok and Copilot

On Linux x86-64, standalone Blood `term-llm` accepts the existing Go `proxy.tag` setting for three startup-selected streams on an authorized v2 proxy: canonical `grok` over Responses, and canonical `copilot` over Chat Completions or Responses. Plain model selections and supported effort-suffixed selections still work. There are no new flags, YAML settings, credential sources, or permissions.

## Configure the tag and select a model

Keep the canonical provider blocks, authorized proxy, and applicable model restrictions. Set `proxy.url` to the proxy root, not the advertised inference mount or an operation URL. The uppercase values below are placeholders for the existing URL and untagged caller token. The model IDs illustrate selection, not live availability or entitlement.

```yaml
default_provider: grok
provider_discovery: config
providers:
  grok:
    model: grok-4.6
    allowed_models: [grok-4.6, grok-4.6-high]
  copilot:
    model: gpt-4.1
    allowed_models: [gpt-4.1, gpt-5.4, gpt-5.4-high]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  tag: client-lab
  providers: [grok, copilot]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p grok:grok-4.6-high 'Check Grok Responses'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p copilot:gpt-4.1 'Check Copilot Chat Completions'
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p copilot:gpt-5.4-high 'Check Copilot Responses'
```

`proxy.tag` is an attribution label, not an access grant. It may contain 1–64 ASCII characters, starts with a letter or digit, and otherwise permits letters, digits, `.`, `_`, and `-`. Use a YAML string, such as `client-lab`. For these streams, digit-leading labels and the words `true`, `false`, `null`, `yes`, `no`, `on`, `off`, `y`, and `n` (case-insensitive) stay on the SDK path, even when quoted. The native YAML reader does not retain quoting, so it cannot safely distinguish a literal label from a YAML value that Go might convert. As in Go, a nonempty tag requires an untagged proxy-issued client token (`sk-tlp-` followed by 64 lower-case hexadecimal digits). The client appends the tag once before discovery; do not append it yourself or configure a tag on an already tagged token. Omitting the tag preserves the existing untagged behavior.

| Startup selection | Scoped catalog and stream |
| --- | --- |
| Grok, plain ID | No inference catalog lookup; streams to `/responses` on the Grok mount. |
| Grok, effort-suffixed ID | Reads the mount's `/models`; an eligible split selector such as `grok-4.6-high` sends `grok-4.6` with `reasoning.effort: high` and `reasoning.summary: auto` to `/responses`. |
| Copilot, plain or advertised effort-suffixed ID | Reads the mount's `/models`; the existing catalog rules select `/chat/completions` or `/responses`. An advertised effort is sent separately as `reasoning_effort` or `reasoning.effort`, respectively. An exact catalog ID takes precedence over splitting a suffix. |

Both the requested selector and a different resolved wire ID must satisfy each applicable exact allowlist. The catalog supplies availability and metadata, not permission. A `models` list of scalar names can accompany the tag and selector, but grants nothing. Copilot's `gpt-5.4-high` example assumes the binding advertises Responses and the `high` effort for `gpt-5.4`. The `models` command is unchanged; listing is neither a prerequisite nor a model grant.

## Binding, approvals, and SDK limits

Like Go, the native path uses the tagged bearer for `GET /_proxy/client/v2/providers`, for any needed `/models` lookup, and for inference on the exact returned provider mount. Approved tool follow-ups reuse the same binding, tagged bearer, model, and effort for that turn. They do not repeat discovery or append a second tag. The proxy owns upstream authentication. Neither a local Grok or GitHub login nor direct endpoint, key, or header overrides supply the binding. Invalid settings or a denial do not grant access. Once native I/O is attempted, the client does not retry a failed operation, launch the SDK, switch protocols, or fall back to a direct endpoint.

- `chat -p PROVIDER:MODEL` selects the route at startup. Ordinary `serve web -p PROVIDER:MODEL` uses its startup selection for inbound `/ui/v1/responses` and checks policy each turn. The request cannot rebind the provider or grant tools. This does not change the separate inbound `/ui/v1/chat/completions` route or installed web-agent runtime.
- `exec --print-only -n 1 -p PROVIDER:MODEL` prints a suggestion without running it. `edit --dry-run -p PROVIDER:MODEL -f FILE` previews a change; applying it still requires explicit approval. Tool, workspace, and Guardian restrictions remain in force. This does not extend live `/model` switching, Guardian reviewer routing, child or swarm runs, or attached steering.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations outside this native subset, including direct subscription login and inference, named Grok and Copilot profiles, file-backed or other reference forms for inference tokens, `srv://` routing, `fast`, mapped model entries, an explicit provider `url`, and provider-specific settings such as `reasoning`. This change does not add provider-local proxy bindings or change direct exceptions. Unsupported configurations retain their existing path before native I/O; the SDK does not make invalid configurations valid or bypass policy. Grok Build CLI (`grok-bin`) and `xai` are not part of this change.

## Verify offline

From the standalone source directory, pass absolute executable paths. The standalone tests copy only the CLI into an empty private directory and use disposable homes, workspaces, and numeric loopback peers. Go is a comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8n/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8M=/absolute/path/to/B8m/term-llm

for test in tests/test_b8n_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8n_parity.py "$GO" go
python3 -B tests/b8n_parity.py "$B8M" b8m
python3 -B tests/b8n_parity.py "$BLOOD" b8n
```

In the initial loopback comparison, pinned Go and standalone B8n streamed all three tagged plain selections; CLI-only B8m needed the SDK and sent no provider HTTP. The differential also covers Grok and Copilot Responses with `-high`. Go and B8n completed all ten cases (five selectors, each with and without a tag), checking the exact bearer on every operation and a real file read with a paired tool result. CLI-only B8m completed the five untagged cases and stopped before HTTP in all five tagged cases. The standalone checks also exercised `models --refresh`, repeated Web turns, PTY approvals, print-only exec and explicit edits. A separate Guardian denial left the file untouched and the foreground binding unchanged. Only `b8n` parity mode checks this release’s remaining SDK-only cases and live-rebind limits. These offline transport and policy checks do not certify any live proxy, service, account, or model.
