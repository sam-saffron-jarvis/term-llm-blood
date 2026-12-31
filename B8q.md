# B8q — Anthropic Messages through a delegated Bedrock proxy

On Linux x86-64, standalone Blood `term-llm` supports streaming Anthropic Messages through an existing authorized term-llm v2 proxy with a scoped Bedrock inference mount. It handles both AWS binary EventStream (`application/vnd.amazon.eventstream`) and server-sent events (`text/event-stream`). The B8p OpenAI Responses route remains available on the same kind of proxy. There are no new flags, YAML fields, or permissions.

## Configure and select Bedrock

Keep your existing Go-compatible configuration. `proxy.url` is the proxy root, not a mount or an operation URL. Select the exact configured provider name; it must be delegated and match the ID of the discovery record with the Bedrock inference mount. For a named provider, set `type: bedrock` in its own block and use its name in `proxy.providers`, the discovery record, and `-p NAME:MODEL` or `default_provider`. A named provider cannot borrow the canonical `bedrock` mount.

The URL and caller-token values are placeholders. The model ID is an example, not a claim about availability or entitlement.

```yaml
default_provider: bedrock
provider_discovery: config
providers:
  bedrock:
    type: bedrock
    model: us.anthropic.claude-haiku-4-5-20251001-v1:0
    allowed_models: [us.anthropic.claude-haiku-4-5-20251001-v1:0]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  providers: [bedrock]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0 'Check the stream'
```

Use one of the supported selectors for ordinary Messages:

- A full Bedrock Anthropic model ID, starting with `anthropic.`, `us.anthropic.`, `eu.anthropic.`, `ap.anthropic.`, or `global.anthropic.`. Explicit IDs retain their prefix regardless of `region`.
- An explicit inference-profile ARN of the form `arn:aws:bedrock:REGION:ACCOUNT_ID:inference-profile/PROFILE_ID`, with a 12-digit account ID. The CLI treats it as an opaque ID; it does not look up the profile or grant access to it.
- A simple local `model_map` alias for a supported full ID. If there is no local map entry, the built-in friendly name `claude-sonnet-4-6` resolves with the Go regional rule: a literal `region` beginning `eu-` or `ap-` selects that prefix; any other or omitted value selects `us.`. For other friendly names use an explicit full ID or a local map; the rest of Go’s built-in friendly table is not part of this path.

The native mapping accepts at most 256 simple lowercase alias keys with literal values. It does not expand references, chain aliases, or override a qualified Anthropic ID or ARN. The requested selector and the resolved wire ID must both pass each applicable provider, proxy, and built-in agent model restriction. Discovery cannot grant access beyond local policy. Do not remove allowlists or change delegation to force the native path.

The CLI sends the proxy-issued caller bearer to discovery and inference. The existing optional `proxy.tag` is for attribution, not authorization. The CLI does not provision an AWS account, load AWS credentials or AWS config, sign AWS requests, or pass local AWS authentication headers to the proxy on this path.

## Reference behavior and tool follow-ups

As in Go, the CLI discovers the mount at `GET /_proxy/client/v2/providers` and posts under that mount to `/model/<escaped-model-id>/invoke-with-response-stream`. The model ID occupies one URL path segment (`:` and `/`, for example, are encoded as `%3A` and `%2F`). The request body uses Messages fields and `anthropic_version: "bedrock-2023-05-31"`; it does not put the model or a `stream` flag in the body. Positive output budgets are capped against the curated Bedrock model limits when known. For example, the resolved `us.anthropic.claude-sonnet-4-6` caps a request for 200,000 output tokens at 64,000. An ARN is not a model catalog key.

The AWS media type selects the binary decoder; other successful response media types are parsed as SSE, as in Go. A response must still carry a complete Messages event sequence, including `message_start` and `message_stop`; a JSON completion is not a stream. The client validates binary frames and sends decoded Messages events through the same tool loop as SSE. It reports input and output token usage, with cache reads and writes included in the normalized input count. An incomplete or failed stream cannot authorize a tool batch. The native response limit is 8 MiB per stream.

Approved client-side tool calls and results are sent as Messages history in a follow-up on the same scoped mount, with the same bearer and resolved model. A provider request does not grant permission to execute its tools. Use startup selection in supported foreground callers; ordinary Web Responses (`POST /ui/v1/responses`) keeps that binding and enforces per-turn policy. `exec --print-only` prints a suggestion without executing it. `edit --dry-run` previews only; applying edits still requires explicit approval. A Guardian denial is reported back as a failed tool result, without changing the foreground route. There is no expansion of live rebind, Guardian reviewer routing, or child or swarm routing.

For a supported Bedrock OpenAI ID the CLI still uses the B8p Responses transport at `/openai/v1/responses` under the scoped mount. OpenAI effort selection and replay remain separate from Messages.

## When the SDK is still needed

Keep the matching `term-llm-provider-sdk` sibling for otherwise supported setups outside the native path. This includes direct Bedrock or local AWS credential sources, other Bedrock protocols, reference-backed proxy tokens, `srv://` routing, provider-local proxy bindings, the special `fast` selector, structured model overrides, and Anthropic modes requiring hosted search or unported thinking, context, or effort suffix handling. Other ARN forms, beta invocation variants, ambiguous tags, unsupported provider fields, and models requiring adaptive thinking or signed reasoning replay remain outside this ordinary Messages path. This is not a change to Bedrock model listing. A discovery row still needs an exact scoped binding; unsupported discovery metadata, such as a remote model map, is not used to reroute the request.

Unsupported local configurations and modes can select the SDK before native HTTP begins. A missing or invalid discovery binding, authorization refusal, or stream failure does not trigger an SDK launch, a retry, or a switch to a direct endpoint after native I/O. The SDK does not bypass local or proxy permissions.

## Verify offline

From the standalone source directory, pass absolute executable paths. The fixtures physically copy only the CLI into an empty private directory and use disposable state and numeric loopback peers. The pinned Go executable is a comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8q/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8P=/absolute/path/to/B8p/term-llm

for test in tests/test_b8q_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8q_parity.py "$GO" go
python3 -B tests/b8q_parity.py "$B8P" b8p
python3 -B tests/b8q_parity.py "$BLOOD" b8q
```

These tests cover both streaming formats, scoped authorization, model-ID escaping, authorized tool follow-ups, and terminal failures without route switching. The Go comparison checks the request and stream behavior, and the B8p baseline demonstrates the previous pre-I/O SDK fallback while exercising the existing OpenAI route. Version-specific parity keeps current SDK gaps separate from the standalone route tests. Loopback tests do not certify any live proxy, AWS account, service, or model.
