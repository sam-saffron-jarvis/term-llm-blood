# B8p — OpenAI Responses through a delegated Bedrock proxy

On Linux x86-64, standalone Blood `term-llm` can stream OpenAI model inference through an existing authorized term-llm v2 proxy that advertises a scoped Bedrock inference mount. This is not direct AWS access. The CLI uses the proxy-issued caller bearer for discovery and inference; it does not load AWS credentials, sign AWS requests, or provision an account. There are no new flags, YAML fields, or permissions.

## Configure and select Bedrock

Keep your existing Go-compatible configuration. Point `proxy.url` at the proxy root, not a mount or operation URL. The client discovers the Bedrock mount at `GET /_proxy/client/v2/providers` and posts to `/openai/v1/responses` **under that mount**. The discovery record must match the selected provider ID and advertise its Bedrock route. The client does not infer a mount from a model ID or use another provider's mount. The values below are placeholders and model ID examples, not a claim of availability or entitlement.

```yaml
default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: global.openai.gpt-6-luna
    allowed_models: [global.openai.gpt-6-luna, global.openai.gpt-6-luna-high]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [bedrock]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p bedrock:global.openai.gpt-6-luna-high 'Check the stream'
```

Use a full Bedrock OpenAI ID, such as `openai.MODEL` or `global.openai.MODEL`, not a bare OpenAI model name or an AWS ARN. The geographic prefix, if present, is part of the wire ID. In the example the wire model is `global.openai.gpt-6-luna` and the effort is `high`. A local `model_map` under the selected provider can supply a simple alias for a full supported wire ID. For example, add `model_map: {luna: global.openai.gpt-6-luna}` and include `luna-high` in the example `allowed_models` before selecting `-p bedrock:luna-high`. Each applicable local or proxy allowlist must admit both the requested selector (`luna-high`) and the distinct resolved wire ID. The same rule applies to built-in role restrictions. Native selection uses the local map only. Use simple lowercase alias keys starting with a letter and literal model IDs as values. The native map is bounded to 256 entries and the provider-name/map projection to 64 KiB. It does not expand references, chain aliases, or translate ARNs.

To select a named profile, put `type: bedrock` under that name and use the **same name** in `proxy.providers`, in the advertised provider ID, and when selecting it with `-p NAME:MODEL` or `default_provider: NAME`. A named provider cannot borrow the canonical `bedrock` mount. The proxy's existing provider and model restrictions still apply. Do not remove an allowlist or change delegation to force the native path.

An untagged literal proxy-issued bearer works as before. If using optional `proxy.tag`, the client appends it to an untagged proxy-issued `sk-tlp-` caller token once and sends the same tagged bearer for discovery and inference. Use a 1–64 character ASCII label starting with a letter and using only letters, digits, `.`, `_`, or `-`; avoid YAML boolean and null spellings such as `on` or `true`. The tag is attribution, not authorization.

## Reference behavior and policy

Go checks an exact `model_map` alias before interpreting an effort suffix. If that alias maps to a different OpenAI ID, the suffix in the alias does not itself select an effort. Otherwise Go recognizes one final lowercase `-none`, `-minimal`, `-low`, `-medium`, `-high`, `-xhigh`, or `-max` and resolves the remaining base. Explicit per-request effort, where supplied by the caller, takes precedence over the selected suffix, which takes precedence over the configured startup model's suffix. At CLI startup, an explicit `-p NAME:MODEL` replaces the configured model before these rules run. In particular, an explicit bare ID does not inherit a suffix from an overridden YAML default. These are selection rules, not a guarantee that a model accepts every effort.

The Responses request streams with `store: false` and requests encrypted reasoning with an automatic summary. The native client uses an opaque per-turn prompt-cache key, not a persistent session identifier or a Copilot session header. Tool results and eligible Responses reasoning are sent as turn history rather than relying on a server-side response ID. Approved tool follow-ups stay on the same scoped mount with the same bearer, resolved model, and effort. Go's Bedrock OpenAI path uses term-llm search tools rather than enabling hosted Bedrock search; the native path does not grant hosted search or additional tools.

Use `-p bedrock:MODEL` at startup (`ask`, `chat`, or ordinary `serve web`, for example). Inbound `/ui/v1/responses` keeps the startup binding and per-turn checks. `exec --print-only -n 1` prints without executing; `edit --dry-run -f FILE` previews without applying, and applying still requires explicit approval. Existing workspace, tool, model, and Guardian controls still apply. This does not extend live model rebinding, Guardian reviewer routing, or child or swarm routing.

## When the SDK is still needed

Keep the matching `term-llm-provider-sdk` sibling for otherwise supported setups outside this path. Direct Bedrock (including local AWS credential sources), Bedrock Claude via Messages over SSE or AWS EventStream, and other Bedrock protocols are not ported. The native Responses path also does not handle reference-backed proxy tokens, `srv://` routing, provider-local proxy bindings, ambiguous YAML tags, the special `fast` selector, or structured `models` overrides. The scoped startup gate accepts the ordinary provider fields shown above, scalar `models` metadata, `enabled`, a literal `region` and an optional ordinary `fast_model` for non-`fast` requests. A delegated binding replaces static local endpoint (`base_url`), key and headers; it never sends those values to the proxy. An explicit `url`, local AWS profile settings and additional provider-specific options stay with the SDK. The selected discovery row must have exactly one compatible route. Native discovery accepts omitted configuration or a matching type, model hint and literal model allowlist; unsupported metadata such as a discovered `model_map` stops that request before inference. This is not a native Bedrock model-listing change. Unsupported local configurations and modes remain on the SDK path before native HTTP starts. A missing or invalid discovery binding, authorization refusal, or stream failure does not trigger a replay, an SDK launch, or a switch to a direct endpoint. The SDK does not bypass policy or make an invalid configuration valid.

## Verify offline

From the standalone source directory, pass absolute paths to the executables. Each fixture copies only the CLI into an empty private directory and uses disposable state and numeric loopback peers. The pinned Go executable is a test comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8p/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8O=/absolute/path/to/B8o/term-llm

for test in tests/test_b8p_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8p_parity.py "$GO" go
python3 -B tests/b8p_parity.py "$B8O" b8o
python3 -B tests/b8p_parity.py "$BLOOD" b8p
```

The Go differential covers prefixed and unprefixed versioned IDs, a configured effort and explicit startup override, mapped and literal suffixes, an authorized workspace read with encrypted-reasoning replay, and exact alias precedence over an effort-looking suffix. The standalone tests also exercise named binding, tagged authorization, and refusal without route switching. Shared-caller cases cover per-turn Web policy, PTY approvals, independent Guardian denial, print-only exec, and deny/apply edit prompts. Candidate parity keeps the unported protocol assertions separate from enduring route tests. These checks do not certify any live proxy, AWS account, service, or model.
