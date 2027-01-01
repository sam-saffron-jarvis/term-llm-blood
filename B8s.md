# B8s — pinned OpenCode Go selectors on named delegated profiles

On Linux x86-64, standalone Blood `term-llm` can select an already-supported pinned OpenCode Go model at startup on an eligible custom-named profile delegated through an authorized term-llm v2 proxy. This uses the same named, scoped route as plain catalog-resolved inference. It does not change canonical `opencode-go` inference, direct routes, or named model listing. There are no new flags, YAML fields, or permissions.

## Select the profile and model

Keep the existing Go-compatible configuration. The key under `providers` identifies the profile; `type: opencode-go` identifies the adapter. Use an unreserved lowercase name up to 64 characters, starting with a letter or digit and containing only letters, digits, hyphens, or underscores. The name must not be a built-in provider, YAML boolean or null spelling, `-bin` companion name, or OpenCode proxy subroute. If `proxy.providers` is set, include the exact profile name: `opencode-go` alone does not delegate a custom name. Omitting `proxy.providers` uses the existing proxy-all behavior except for `proxy.direct` exclusions by name or type; `proxy.providers: []` disables delegation. Set `proxy.url` to the proxy root, not to an inference mount or operation URL.

Here the URL and caller token are placeholders. The example assumes the proxy already grants this profile and offers the selected model. The named profile needs its own `model` or an explicit selector; it does not inherit the canonical default model.

```yaml
default_provider: workbench
provider_discovery: config
providers:
  workbench:
    type: opencode-go
    model: gpt-6-luna
    allowed_models: [gpt-6-luna, gpt-6-luna-high]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [workbench]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p workbench:gpt-6-luna 'Explain this selection in one sentence.'
term-llm --config "$CONFIG" models -p workbench --json
```

Use `NAME:MODEL` for startup selection; use just `NAME` with `models`. B8r live listing and `models --stale` keep their existing behavior. A listed or configured choice does not grant inference.

## Which selectors qualify

Use the exact spelling of a selector already supported by the standalone OpenCode Go pinned routes, including their supported effort suffixes. For an effort selector such as `gpt-6-luna-high`, a scoped literal ID wins. Otherwise only the selector’s preset base can supply the effort: that base must be available on the selected mount, and its metadata must advertise the effort. The requested selector and final wire model must each pass the applicable exact local, discovery, and agent model restrictions. In the example, both `gpt-6-luna-high` and `gpt-6-luna` are locally allowed so the variant can resolve to the base if scoped availability and metadata agree.

| Representative exact selector | Protocol with matching family metadata | Family-specific behavior |
| --- | --- | --- |
| `deepseek-v4.1-flash` | Chat Completions | `reasoning_effort` when set; DeepSeek reasoning history |
| `gpt-6-luna` | Responses | `reasoning.effort` when set; streaming with `store: false` |
| `gemini-4-argon` | Gemini streaming | Thinking level or a supported catalog thinking budget |
| `claude-haiku-5-5` | Anthropic Messages | Haiku adaptive thinking, with the existing Messages effort and budget handling |

B8s recognizes 57 base IDs and 231 selectors counting effort variants. The exact inventory comes from `src/oc_rules.blood` plus the existing DeepSeek spellings in `src/oc_target.blood`. For example, `deepseek-v4-pro-fast` is a literal model, not a request for the `fast` effort on `deepseek-v4-pro`.

This is not a prefix match for new versions or variants. An unknown spelling or unsupported suffix within the 21 reserved model families does not trigger a native discovery or catalog probe, even if the selector is locally allowed. Other eligible plain catalog-resolved IDs keep the B8l path.

## Binding, metadata, and tools

1. The client uses its proxy-issued caller credential for `GET /_proxy/client/v2/providers`. The discovery provider ID must match the exact YAML key and advertise one consolidated HTTP inference route with `profile: opencode-go` and `websocket: false`. The matching record supplies the mount and its model restrictions; the client does not derive a mount from the name or borrow the canonical entry or another profile’s mount. An ambiguous, missing, unsafe, or incompatible binding fails closed.
2. The client loads `<mount>/models` for scoped availability. Like Go, it looks up the corresponding public metadata under `opencode-go`, not under the custom name, and joins on an ID from the selected mount. The separate public GET carries no proxy or provider credential, user payload, or tool output. Metadata supplies protocol and related effort or limit information through the existing codecs; it does not grant model access, choose a different mount, or turn a URL in the catalog into an inference destination. Direct provider credentials and headers are not forwarded.
3. Inference remains on the discovered binding. Chat Completions and Responses use `/chat/completions` and `/responses` under the mount; Messages uses `/messages/v1/messages`, and Gemini uses `/gemini/models/<encoded-model>:streamGenerateContent?alt=sse`, also under that mount. The protocol adapters use their existing family-specific requests rather than sending all four models as Chat Completions. Approved tools use the existing local policy; a follow-up uses the already-resolved binding for that turn. A model asking for a tool cannot approve it.

An available literal with no matching row in a successfully decoded public catalog uses the existing availability-only protocol defaults (Responses for `muse-spark-`, Gemini for `gemini-`, otherwise Chat Completions). The pinned table does not override the selected mount’s live metadata. A missing public row cannot advertise an effort.

Go may fall back when catalog lookup fails; this native route does not. After native I/O starts, a failed lookup, denied request, or broken stream does not launch the SDK, retry the request, switch protocols, or attempt a direct endpoint.

## Shared callers and limits

- Terminal `chat -p NAME:MODEL` selects the startup route and checks policy on subsequent turns. It does not expand live `/model` rebinding or attached steering.
- `exec --print-only -p NAME:MODEL` prints a suggestion without executing it. `edit --dry-run -p NAME:MODEL -f FILE` previews changes; applying an edit still requires explicit approval.
- Ordinary `serve web -p NAME:MODEL` keeps the server’s startup binding for `POST /ui/v1/responses` and checks policy each turn. A request cannot rebind the model or grant tools. This does not extend the inbound `/ui/v1/chat/completions` endpoint, installed web-agent runtime, Guardian, child, or swarm routes.
- Keep the matching `term-llm-provider-sdk` sibling for otherwise supported configurations and modes outside the native subset, for example `srv://` routing, provider-local proxy settings, structured model mappings, the special `fast` selector, model selectors not handled by the native paths, or credentials requiring additional reference resolution. Existing literal proxy caller tokens, supported tags, and eligible absolute `file:///` tokens with HTTPS retain their earlier behavior. A discovery response advertising separate protocol mounts remains incompatible with the consolidated native path; it is not a post-I/O SDK handoff. Installing the SDK does not make a denied or invalid configuration valid.

## Verify offline

From the standalone source directory, give the test scripts absolute executable paths:

```sh
BLOOD=/absolute/path/to/B8s/term-llm
B8R=/absolute/path/to/B8r/term-llm
GO=/absolute/path/to/pinned/go/term-llm

for test in tests/test_b8s_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8s_parity.py "$GO" go
python3 -B tests/b8s_parity.py "$B8R" b8r
python3 -B tests/b8s_parity.py "$BLOOD" b8s
```

On the offline comparison, Go and B8s both completed all four named pinned streams with a real `read_file` round trip; standalone B8r stopped before provider HTTP on all four. The plain control completed on all three. Go’s workspace prompt was approved only for the disposable session.

The standalone fixtures physically copy only the CLI into an empty private directory and use disposable state and numeric loopback endpoints, including the public catalog override. The Go binary is a comparator, not a runtime dependency. The differential checks the four pinned inference protocols and a plain dynamic control; the evergreen tests check scoped routing, tool follow-ups, shared callers, and denials. Candidate parity mode owns version-specific SDK gaps. These tests exercise offline requests and responses, not the availability or authorization of any live proxy, account, service, or model.
