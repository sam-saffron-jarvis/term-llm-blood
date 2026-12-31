# B8j — existing YAML options for delegated OpenCode Go

On Linux x86-64, standalone Blood `term-llm` can use more existing Go YAML configurations for **startup-selected, catalog-resolved inference** through the canonical `opencode-go` proxy route. There are no new flags, YAML fields, pinned models, credential sources, or permissions.

## Select the model at startup

Use the canonical `providers.opencode-go` block and a global proxy that delegates `opencode-go`. The example shows `models` and `proxy.tag` together; either may also be used on its own. Replace the placeholders with the corresponding configuration values. `PROXY_ROOT` is the proxy root, not the advertised inference mount or catalog URL.

```yaml
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: example-model
    models: [example-model]
    allowed_models: [example-model, example-model-high]
proxy:
  url: "PROXY_ROOT"
  token: "PROXY_ISSUED_CALLER_TOKEN"
  tag: client-lab
  providers: [opencode-go]
```

```sh
term-llm --config "$CONFIG" ask --text --no-search --no-session \
  --tools none -p opencode-go:example-model-high 'Check the stream'
```

- **`models`** is a YAML sequence of model ID strings, not a list of mapping objects. As in Go, it is model list metadata, not an `allowed_models` grant, a wire-ID mapping, or a substitute for scoped availability on this inference path.
- **`proxy.tag`** is an attribution label, not a credential or grant. Go and Blood append it to an untagged canonical proxy-issued caller token before discovery and use that tagged token on the same binding. The label is 1–64 ASCII characters, starts with a letter or digit, and otherwise permits letters, digits, `.`, `_` and `-`. Do not configure a tag on an already tagged token. YAML-ambiguous labels, such as `true` or labels starting with a digit, remain on the SDK path.
- **`proxy.token: "file:///…"`** uses the existing scoped credential resolver. The native file form requires HTTPS, the standard user config (`config.yaml` or `config.yml`), and a private, user-owned regular token file addressed by a canonical, unescaped absolute local path, not a symlink. Use nonempty path components made of ASCII letters, digits, `-`, `.`, `_`, or `~`; `.` and `..` segments are not supported. Leave `--config` unset to use the standard location. The file must resolve to a scoped bearer token of at least 16 characters; the same tag rules then apply. Malformed file data, including embedded NUL bytes, is rejected before discovery, with no SDK retry. No new secret source or file access mode is enabled.

The existing proxy-all form still delegates unless `opencode-go` has a direct exception; `proxy.providers: []` does not delegate it. The `models` command and ordinary pinned inference retain their previous behavior; this does not add tagged proxy support to those paths. Listing is not a prerequisite to inference, and a listed model is not an authorization grant.

## Routing and permissions

The configured proxy and discovery response choose the mount. Scoped `/models` establishes availability. The separate public catalog supplies protocol and effort metadata, not permission or an inference destination. The public request carries no proxy credentials, tag, or user payload. An exact scoped ID wins over an effort suffix; otherwise a variant must name a scoped base and a catalog-advertised effort. Both the selected ID and the resolved wire ID must satisfy the applicable exact local, delegated and agent checks. The reserved pinned families are unchanged.

Approved tool follow-ups stay on the resolved binding. A failed native lookup or stream does not start the SDK, fall through to direct inference, guess another protocol, or replay the request. Unsupported configurations and modes keep their existing SDK path, chosen before native I/O.

For eligible shared callers, the startup selection does not replace per-turn policy. `exec --print-only` prints without running commands, and `edit --dry-run` only previews a diff; applying an edit still requires explicit approval. Ordinary web Responses (`POST /ui/v1/responses`) uses the server’s startup selection and rechecks policy each turn. The inbound Chat Completions endpoint, installed web-agent runtime, Guardian, child and swarm runs, attached steering, and `/model` live rebinding retain their previous limits.

## When the SDK is still needed

Keep the matching `term-llm-provider-sdk` sibling for supported configurations and modes outside this subset, including named provider aliases, configured model mappings, `srv://` routing, the special `fast` selector, and credential reference forms that are not eligible for native resolution (including file references with an HTTP proxy root). Provider-specific proxy configuration is not newly supported by this native route. Direct OpenCode Go paths are unchanged; this does not add an unpinned default public API route. The SDK is not a way to bypass a denial or invalid configuration.

## Verify offline

From the standalone source directory, supply absolute executable paths. The fixtures physically copy only the CLI into an empty private directory, use disposable homes and workspaces, and run the proxy and any public catalog lookup against synthetic numeric loopback peers. The Go executable is a comparator, not a runtime dependency. The HTTPS fixtures use the existing OpenSSL test helper to generate a one-day certificate trusted only by the disposable test process.

```sh
BLOOD=/absolute/path/to/B8j/term-llm
B8I=/absolute/path/to/B8i/term-llm
GO=/absolute/path/to/pinned/go/term-llm

for test in tests/test_a12_discovery.py tests/test_a12_stale.py tests/test_b8j_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
python3 -B tests/b8j_parity.py "$GO" go
python3 -B tests/b8j_parity.py "$B8I" b8i
python3 -B tests/b8j_parity.py "$BLOOD" b8j
```

The differential checks actual streamed replies and wire requests for plain Chat Completions and an effort selector on Responses. Pinned Go streamed the ordinary control, scalar `models`, `proxy.tag`, their combination, and private file-token cases over both HTTPS and HTTP loopback. The combined `models` and `proxy.tag` checks also cover the different authentication headers used by Gemini and Messages. CLI-only B8i streamed both ordinary controls and reported the missing SDK before HTTP in the other twelve cases.

CLI-only B8j streamed all 12 eligible cases. The `b8j` mode also verified four pre-I/O SDK boundaries: HTTP file references on both primary protocols, an aliased provider, and a model mapping. The reusable tests exercise routes, permissions, and failure behavior without requiring these gaps to stay permanent. Offline checks do not certify any live account, model, proxy, or service.
