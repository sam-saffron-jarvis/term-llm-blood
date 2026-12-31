# B8k — named direct OpenCode Zen and OpenCode Go profiles

On Linux x86-64, standalone Blood `term-llm` can stream inference and list live models for newly named provider profiles explicitly typed `zen` or `opencode-go` in existing Go-compatible YAML. This applies to direct profiles with a supported custom API base. It adds no flags, YAML fields, pinned model IDs, or permissions.

## Configure and select a profile

Choose a new name under `providers`, such as `researchlab` or `model-lab`. Use a lower-case alphanumeric name with optional internal hyphens or underscores, not a built-in name, a companion-style `-bin` key, or a reserved OpenCode proxy subroute. Use that name in `default_provider` or `-p`, and put the transport family in the profile's `type`. Set `base_url` to the API root, not a `/models` or inference URL. Use HTTPS, or HTTP on numeric loopback, without URL credentials, a query, or a fragment. Use custom hosts outside `opencode.ai` and its subdomains. The placeholders below are not working URLs or credentials.

```yaml
default_provider: researchlab
provider_discovery: config
providers:
  researchlab:
    type: zen
    base_url: "ZEN_API_ROOT"
    api_key: "ZEN_PROVIDER_KEY"
    model: deepseek-v4-flash
    allowed_models: [deepseek-v4-flash]
  model-lab:
    type: opencode-go
    base_url: "OPENCODE_GO_API_ROOT"
    api_key: "OPENCODE_GO_PROVIDER_KEY"
    model: future-fixture-44
    allowed_models: [future-fixture-44]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p researchlab:deepseek-v4-flash 'Check the stream'
term-llm --config "$CONFIG" models -p researchlab --json
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p model-lab:future-fixture-44 'Check the stream'
term-llm --config "$CONFIG" models -p model-lab --json
```

Here `future-fixture-44` is an offline test ID; neither example implies availability on any deployment. The selected name identifies the profile and its policy; its type selects the wire adapter. As in Go, a configured literal key takes precedence over the type’s environment variable (`ZEN_API_KEY` or `OPENCODE_API_KEY`). The CLI does not borrow an endpoint, configured key, model, headers, or allowlist from `providers.zen`, `providers.opencode-go`, or another named profile.

## Routing and model policy

- **Zen** uses the selected base's `/chat/completions` for streaming and `/models` for live listing. The aliases `bigpickle`, `big_pickle`, and `big pickle` normalize to `big-pickle` for inference. For a restricted profile use `big-pickle` in both YAML and the selector. A token alias must itself be allowed as well as its normalized ID; the spaced spelling is for unrestricted profiles. A trailing lower-case `-minimal`, `-medium`, `-xhigh`, `-high`, `-low`, or `-max` becomes a separate reasoning effort (an explicit request effort takes precedence). The live listing filters Big Pickle and `-free` IDs; filtering is not an inference denylist.
- **OpenCode Go** resolves against the selected base's availability-only `/models` before inference, even for a model name that resembles a built-in preset. It does not use a pinned public model table for named profiles. Configure `model` in the selected block or pass it explicitly; this adapter does not borrow the canonical OpenCode Go default. Ordinary IDs such as `future-fixture-44` stream on `/chat/completions`; `muse-spark-` uses Responses and `gemini-` uses the Gemini streaming endpoint. A literal catalog match takes precedence over interpreting a trailing effort word. A successful lookup that misses an ID still permits a request under local policy; a single known effort suffix is then split. Lookup errors are terminal.
- **Policy** applies to both the selected and resolved wire IDs, including after a suffix split. Provider `allowed_models` is exact and case-sensitive. A built-in agent’s restrictions use the profile name, not the protocol type. A scalar `models` sequence is discovery metadata, not a grant.
- **Live listing** queries the selected profile's own `/models`, not a public metadata service. The response is model discovery, not authorization, and listing is not a prerequisite for inference. The standalone output need not match Go JSON byte for byte: Blood only renders eligible IDs actually returned by the peer; Go can supply additional fields or synthesize entries from explicit allowlist IDs. Use plain `models -p NAME` for a live list; `--refresh` is not supported for these named types. Listing or choosing a model grants no tool or workspace permission.
- Start a new `chat` with `-p NAME:MODEL`; switching a running session into the new named native route, or changing its model in place, is not supported. The startup selection can also be used in eligible `exec`, `edit`, and ordinary Web Responses calls. `exec --print-only` only prints the suggestion; `edit --dry-run` only previews the diff, and applying edits still requires explicit approval. Web Responses (`POST /ui/v1/responses`) retains startup selection and rechecks policy for each turn. This does not expand Guardian routing, the separate inbound `/ui/v1/chat/completions` endpoint, or the installed web-agent runtime.

## When the SDK is still needed

This named route requires an explicitly configured custom base, no active global proxy, and no provider-local proxy binding. Keep the matching `term-llm-provider-sdk` next to the CLI for otherwise supported configurations or modes outside this subset, including delegated named profiles, named profiles without a supported explicit custom base, structured model mappings, the special `fast` selector, stacked OpenCode Go effort suffixes, and credential or header references that require SDK resolution. The change does not enable direct named Guardian review, attached steering, child or swarm transports. A different provider type does not select either of these adapters. A built-in name with a different type is not a new named profile. Do not change delegation or weaken an allowlist to force the native route. A delegated selection does not fall back to the direct base. After native I/O starts, a failed lookup or stream does not trigger a retry, redirect, SDK launch, or route switch. The SDK does not bypass permissions or make invalid settings valid.

## Verify offline

From the standalone source directory, pass absolute executable paths. Standalone tests physically copy only the CLI into an empty private directory. The fixtures use disposable homes and workspaces and synthetic numeric loopback peers. The pinned Go executable is a comparator, not a runtime dependency.

```sh
BLOOD=/absolute/path/to/B8k/term-llm
GO=/absolute/path/to/pinned/go/term-llm
B8J=/absolute/path/to/B8j/term-llm

for test in tests/test_b8k_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8k_parity.py "$GO" go
python3 -B tests/b8k_parity.py "$B8J" b8j
python3 -B tests/b8k_parity.py "$BLOOD" b8k
```

The differential compares eight streamed asks and four live model lists, including two profile names per family, Zen alias and effort handling, and OpenCode Go literal versus split suffixes. The pinned Go CLI and standalone B8k passed all twelve cases. Accepted B8j stopped before provider HTTP in all twelve. Candidate mode separately checks SDK boundaries, `--refresh` and rejected live switches. The evergreen tests cover actual local file reads, stream failures and redirects, exact model and agent policy, authenticated Web Responses, print-only exec, and real terminal approval prompts. These loopback checks do not certify any live account, provider service, or model availability.
