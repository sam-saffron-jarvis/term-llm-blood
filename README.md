# term-llm in Blood

An experimental Linux x86-64 port of [term-llm](https://github.com/term-llm/term-llm)
for asking questions, chatting, previewing shell commands, and running approved
agent workflows. It reads Go-format YAML, but supports only a subset of the Go
CLI. Some provider routes still require the optional Go provider SDK.

Run `./term-llm --help` or `./term-llm help ask` from the checkout. To try it
beside an existing installation, use a separate home and configuration. Where a
guide uses `term-llm`, substitute the absolute path to this binary. See
[how to build](CONTRIBUTING.md#build) if you do not have a binary yet.

| I want to… | Start here |
| --- | --- |
| Configure the CLI, ask a question, or preview a shell command | [CLI workflows](docs/cli.md) |
| Choose a provider, use a proxy, or find out whether I need the SDK | [Providers and transports](docs/providers.md) |
| Run an installed agent, review approvals, or delegate work | [Agents and tools](docs/agents.md) |
| Serve the browser UI or run background jobs | [Web and automation](docs/automation.md) |
| Resume a chat, recover an interrupted turn, or migrate a database copy | [Session history](docs/storage.md), [interruption recovery](docs/agents.md#resume-a-working-conversation-safely) |
| Build, test, or contribute a change | [Contributing](CONTRIBUTING.md) |

The Blood CLI and its C host bindings are in `src/`; start at
[`src/entry.blood`](src/entry.blood). `provider-sdk/` contains the optional Go
adapter. `tests/` contains executable-level checks, and `compat22/` contains
historical database fixtures and a test oracle, not a runtime dependency.

MIT. See [LICENSE](LICENSE), [third-party notices](licenses/), and the licenses
accompanying vendored source.
