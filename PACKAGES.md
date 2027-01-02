# Package map

Every directory under `src/cmd` and `src/internal`. "Same" means the latest
Go [term-llm](https://github.com/term-llm/term-llm) (`origin/main`) has a
directory at the same path. Otherwise the second column names the closest Go
directory whose code this one splits up. `scripts/check_layout.py` fails when a
directory and its row get out of step.

| Directory | Go origin | Purpose |
| --- | --- | --- |
| `cmd` | Same | `main`, command dispatch, help text, and the `exec` and `loop` commands |
| `internal/agents` | Same | Agent lookup and the `agents` command |
| `internal/agents/builtin` | Same | Embedded built-in agent profiles (generated) |
| `internal/agents/profile` | `internal/agents` | Installed agent profiles: YAML, scripts, tools and consent |
| `internal/app/ask` | Same | The `ask` command |
| `internal/app/chat` | Same | The `chat` command: startup, turns and session wiring |
| `internal/app/memory` | Same | Memory mining, promotion, consolidation, freshening, sync and images |
| `internal/app/process` | Same | The `process` command: listing and restart formatting |
| `internal/app/providers` | Same | The `providers` command |
| `internal/app/proxy` | Same | Credential proxy: policy, callers, grants, forwarding and admin |
| `internal/app/proxy/ledger` | Same | Proxy request and charge records |
| `internal/app/proxy/legacyconfig` | Same | Migration of older proxy configuration |
| `internal/app/proxy/listener` | `internal/app/proxy` | Proxy sockets and request intake |
| `internal/app/proxy/requesthistory` | Same | Proxy request history queries |
| `internal/app/proxy/shard` | `internal/app/proxy` | Proxy worker threads and their counters |
| `internal/app/proxy/store` | `internal/app/proxy` | Proxy database reads |
| `internal/app/proxy/usagetap` | Same | Token usage read from proxied responses |
| `internal/app/serve` | Same | The `serve` command and its HTTP host |
| `internal/app/serve/childlifecycle` | Same | Delegated children of web sessions |
| `internal/app/serve/completions` | `internal/app/serve` | The `/v1/chat/completions` endpoint |
| `internal/app/serve/jobs` | Same | Jobs server, scheduler and API |
| `internal/app/serve/jobs/runner` | `internal/app/serve/jobs` | Runs jobs that use a named agent |
| `internal/app/serve/modelswap` | Same | Model and provider switching in web sessions |
| `internal/app/serve/sessioninputs` | Same | Shared session prompt resolution |
| `internal/app/serve/sessions` | `internal/app/serve` | Web sessions, runs, replay and recovery |
| `internal/app/serve/uploads` | `internal/app/serve` | Web attachments |
| `internal/app/serve/webagents` | Same | Agents in the web UI |
| `internal/app/sessions` | Same | The `sessions` subcommands (`delete`, `name`, `tag`, `untag`, `reset`, `autotitle`, filtered `list`) |
| `internal/app/transcribe` | Same | The `transcribe` command |
| `internal/classify` | Same | Classifier selection and the System One request and response shapes |
| `internal/classify/transport` | Same | Classification HTTP exchange, credentials and retries |
| `internal/cli` | Same | Command tree, flags, help, and shell completion library |
| `internal/codemode` | Same | Code Mode: QuickJS cells and their tool bridge |
| `internal/config` | Same | YAML configuration and the `config` command |
| `internal/doctor` | Same | The `doctor` command |
| `internal/edit` | Same | The `edit` command and edit application |
| `internal/embedding` | Same | The `embed` command and embedding requests |
| `internal/emoji` | Same | Local Unicode emoji catalog and search |
| `internal/emoji/testdata` | Same | Shared emoji search ranking parity fixture |
| `internal/guardian` | Same | Automatic review of tool and shell actions |
| `internal/image` | Same | The `image` command and image providers |
| `internal/jobs` | Same | The `jobs` client command |
| `internal/jobs/store` | `internal/jobs` | Jobs database |
| `internal/live` | Same | Browser voice calls |
| `internal/llm` | Same | Provider and model choices for shell completion |
| `internal/llm/core` | Same | Types and rules shared by every provider |
| `internal/llm/engine` | Same | Turn limits, tool-call assembly and finish reasons |
| `internal/llm/factory` | Same | Provider and model selection |
| `internal/llm/mockprovider` | Same | Scripted and replayed provider turns |
| `internal/llm/providers/agyacp` | Same | Antigravity over ACP |
| `internal/llm/providers/anthropic` | Same | Anthropic Messages |
| `internal/llm/providers/bedrock` | Same | AWS Bedrock |
| `internal/llm/providers/clibin` | Same | Claude Code as a provider |
| `internal/llm/providers/gemini` | Same | Google Gemini |
| `internal/llm/providers/opencompat` | Same | OpenAI-compatible chat |
| `internal/llm/providers/responses` | Same | Shared OpenAI Responses transport |
| `internal/llm/providers/responsesproviders/chatgpt` | `internal/llm/providers/responsesproviders` | ChatGPT |
| `internal/llm/providers/responsesproviders/copilot` | `internal/llm/providers/responsesproviders` | GitHub Copilot |
| `internal/llm/providers/responsesproviders/grok` | `internal/llm/providers/responsesproviders` | Grok |
| `internal/llm/providers/responsesproviders/openai` | `internal/llm/providers/responsesproviders` | OpenAI |
| `internal/llm/providers/responsesproviders/opencodego` | `internal/llm/providers/responsesproviders` | OpenCode Go: routing rules, catalogs and chat protocol |
| `internal/llm/providers/responsesproviders/opencodego/gemini` | `internal/llm/providers/responsesproviders` | OpenCode Go over the Gemini protocol |
| `internal/llm/providers/responsesproviders/opencodego/messages` | `internal/llm/providers/responsesproviders` | OpenCode Go over the Messages protocol |
| `internal/llm/providers/responsesproviders/opencodego/responses` | `internal/llm/providers/responsesproviders` | OpenCode Go over the Responses protocol |
| `internal/llm/providers/responsesproviders/zen` | `internal/llm/providers/responsesproviders` | OpenCode Zen |
| `internal/mcp` | Same | MCP client and the `mcp` command |
| `internal/memory` | Same | Memory store, search and the `memory` command |
| `internal/mentions` | Same | Project `@` mention parsing, discovery, fuzzy matching, and model mention helpers |
| `internal/process` | Same | Advisory local process discovery and registry validation |
| `internal/project` | Same | Canonical project directory resolution and workspace matching |
| `internal/providerhttp` | Same | Shared provider HTTP client |
| `internal/proxyclient` | Same | Inference through a delegated credential proxy |
| `internal/render/markdown` | Same | Markdown to terminal text |
| `internal/render/markdown/highlight` | `internal/render/markdown` | Syntax highlighting, one file per language |
| `internal/search` | Same | External web search providers and shared web transport |
| `internal/serveui` | Same | Embedded web UI assets (generated) |
| `internal/serveui/static` | Same | Static web UI shell, icons, manifest and service worker |
| `internal/shellcmd` | Same | Shell command words and allow-pattern matching |
| `internal/session` | Same | Session history and the `sessions` command |
| `internal/session/continuity` | `internal/session` | Chat journal, compaction, branches and crash recovery |
| `internal/session/export` | Same | Session export |
| `internal/session/migrate` | `internal/session` | Session schema upgrades |
| `internal/session/recall` | Same | Bounded current-session conversation recall |
| `internal/session/promptnav` | Same | Reply excerpts for the web sidebar |
| `internal/session/searchrank` | Same | Title and message search tokenization and ranking |
| `internal/session/store` | `internal/session` | Session database reads and writes |
| `internal/share` | Same | Session sharing provider protocol |
| `internal/skills` | Same | Skills and the `skills` command |
| `internal/sqliteutil` | Same | SQLite schema, copying and integrity checks; the `db` command |
| `internal/swarm` | Same | The `swarm` command |
| `internal/termimage` | Same | Images in the terminal |
| `internal/tooldiscovery` | Same | Deferred MCP tool search, `tool_search` and surface planning |
| `internal/tools` | Same | Local tools, their catalog and approvals |
| `internal/tools/agentdelivery` | Same | Child completion barrier and eager delivery policy |
| `internal/tools/agentnotice` | Same | Host-authored child lifecycle notices |
| `internal/tools/agentdto` | Same | Safe child-run result data |
| `internal/tools/agentrun` | Same | Subagents: spawning, steering and supervision |
| `internal/tools/agentrun/builder` | `internal/tools/agentrun` | Build workers on private workspace copies |
| `internal/tools/jobtools` | `internal/tools` | `queue_agent` and `wait_for_jobs` |
| `internal/tools/sessionrecall` | Same | Turn-bound session search and read tool schemas |
| `internal/tools/workspace` | `internal/tools` | Approved workspace readers |
| `internal/tui/chat` | Same | Chat screen, composer and key handling |
| `internal/tui/chat/footer` | `internal/tui/chat` | Chat footer |
| `internal/tui/inspector` | Same | Conversation inspector |
| `internal/udiff` | Same | Unified diff parsing and application |
| `internal/ui` | Same | Shared terminal input, selection and drawing |
| `internal/ui/info` | `internal/ui` | Scrolling information viewer |
| `internal/ui/tooldisplay` | `internal/ui` | Tool call and approval summaries |
| `internal/usage` | Same | The `usage` command |
| `internal/widgets` | Same | Local widget manifests, settings, process lifecycle and reverse proxy |
| `internal/worktree` | Same | Git worktrees, previews, and promotion |
