# Catching up with Go

Go term-llm changes daily. Catch up **before** starting new porting work, so you
don't port code that has already been replaced or build on behavior Go has since
changed.

**Caught up to:** `f3e656eb6b30320556959d1ac8222736dbc56125` (seven commits after v0.9.175)

Every Go change up to and including that commit has been checked, and ported if
it affects a command or area this port has, including anything new Go added there.
Whole commands and areas the port doesn't have yet don't count: port those from
the latest Go when you get to them.

**Still open at or before it:** parts of these commits that the port could not
match yet. Each is described in the guide named here. Close them before they grow.

| Go commit | What is missing | Guide |
| --- | --- | --- |
| `3de9798d8`, `24fdcde98` | `swarm.list`, `read` and `post` in chat's approval-gated bridge; live boards in `serve` and Web Activity; more than 1,024 board records; saved swarm rows in child transcripts | [agents](docs/agents.md) |
| `ccfffb0b6` | Chat saves a handover when the turn ends, not when it happens; web restart recovery; usage split by provider | [storage](docs/storage.md), [automation](docs/automation.md) |
| `ccfffb0b6` | `serve` agents, `serve api` and named jobs accept a remote provider only when it has an `on_refusal` rule; Go accepts any | [automation](docs/automation.md) |
| `39788763d` | The proxy's client config editor, preview and export; discovered rules on routes that still use the Go SDK | [automation](docs/automation.md) |
| `0fe3a3ca3` | Live and saved model lists in [shell completion](docs/cli.md#shell-completion); `ask`, `chat`, `serve` and `serve proxy` still parse their flags a second time behind the command tree | [cli](docs/cli.md#command-tree-coverage) |
| `3a2892f91` | The parent model rules for child agents in `serve web`, which does not start them through the shared lifecycle yet | [automation](docs/automation.md) |
| `cd0a17b94` | A web model switch that shortens or hands over the context; Blood always carries the history over as it is | [automation](docs/automation.md) |
| `f5d7f195b` | Separating retried output in `loop`, which does not stream yet | [cli](docs/cli.md#command-tree-coverage) |

## See what is new

```sh
git -C ../term-llm fetch origin
from=$(grep -m1 -oE '[0-9a-f]{40}' CATCHING_UP.md)
git -C ../term-llm log --reverse --oneline "$from"..origin/main
```

Nothing listed means you are caught up. To see only one area, add its paths:
`-- internal/mcp cmd/mcp.go`.

Prefer to clear the whole list. If it is too long to clear first, catch up at
least the Go packages your work touches, and say in your summary what is left.

## Work through it

1. **Take a clean copy of the latest Go.** The working tree in `../term-llm` may
   hold unfinished work. Use one commit for the whole pass.

   ```sh
   export GO_CHECKOUT="$(mktemp -d)/term-llm"
   git clone -q --shared --no-checkout ../term-llm "$GO_CHECKOUT"
   git -C "$GO_CHECKOUT" checkout -q --detach "$(git -C ../term-llm rev-parse origin/main)"
   make -C "$GO_CHECKOUT" build        # the Go binary to compare with
   ```

2. **Sort the commits, oldest first.** Read each diff, not only its subject: a
   `frontend` commit can also change the server.

   | The commit changes | Do this |
   | --- | --- |
   | Behavior this port has | Port it, with its tests |
   | The web UI, static shell or emoji catalog | `make update-web` once, for the whole range |
   | Built-in agents, tool definitions or another generator's source | Rerun [the generator](CONTRIBUTING.md#source-and-artifact-provenance) |
   | A database schema | Port the migration, and move the test oracle's revision to match |
   | Something new in a command or area this port has | Port it |
   | A command or area this port doesn't have at all | Nothing yet |
   | Only Go internals, Go dependencies, CI or Go's docs | Nothing |

3. **Port the end result.** If later commits rework or revert a change, port what
   `origin/main` does now, not each step on the way.
4. **Compare with the Go binary** you built. Use the same arguments, config and
   input for both, with disposable homes and local fake servers. Output, exit
   status, requests and files should match.
5. **Run the tests** for each area you touched, plus `make layout`.

Keep catching up separate from new features, in its own commits. Name the Go
commits you ported in the message.

## Move the marker

Move **Caught up to** forward only when every commit up to the new one has been
checked and ported. Stop just before the first one that hasn't. If part of a
commit can't be matched yet, list that part under **Still open**. In the same
change:

- Update the revision that `term-llm version` prints, in `src/cmd/version.blood`.
- List work finished beyond the marker under **Ported ahead of it**, and remove
  rows the marker has passed.

The marker is separate from the fixed revision that the SDK and test oracle
[build from](CONTRIBUTING.md#source-and-artifact-provenance), even when the two
are the same commit.
