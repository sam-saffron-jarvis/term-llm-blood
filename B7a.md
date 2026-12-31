# B7a — run an installed agent as a background job

On Linux x86-64, `term-llm serve jobs` runs named-agent jobs in the native scheduler. The `term-llm jobs` client queues work, observes it while the model is still running, and reads the stored result and events. The server uses the existing v2 Jobs API and private job store; there is no new agent manifest or serve configuration format.

## Set up an isolated local instance

Use a disposable home, XDG directories, and a dedicated physical workspace. Keep the workspace separate from the server's launch directory, its configuration, and its stores. Put only synthetic files that the job may read in the workspace. Use a synthetic Chat Completions peer on numeric loopback, not a live provider. The tests below set this all up and clean it up automatically.

For a disposable setup with a peer listening on port `19001`, a minimal `config.yaml` uses the existing Go configuration keys:

```yaml
default_provider: ollama
provider_discovery: config
providers:
  ollama:
    type: openai_compatible
    model: fixture-model
    allowed_models: [fixture-model]
    base_url: http://127.0.0.1:19001/v1
skills:
  enabled: false
```

Install `fixture-reader/agent.yaml` in the disposable user registry (`$XDG_CONFIG_HOME/term-llm/agents`, falling back to `$HOME/.config/term-llm/agents`), with a nonblank, literal `system.md` next to it. An explicit config file does not relocate the registry. The directory and manifest `name` must match. The job does not resolve search-path, built-in, or path selectors and does not expand templates, load memory, or activate skills. `system.md` supplies the agent's installed system instructions, separately from the job's `instructions`. Put a synthetic marker in it if verifying that the named profile was actually loaded.

```yaml
name: fixture-reader
provider: ollama
model: fixture-model
allowed_models: ["ollama:fixture-model"]
max_turns: 4
workspace: none
tools:
  enabled: [read_file]
```

Start from the disposable server directory with the isolated home/XDG environment, `TERM_LLM_CONFIG` pointing at the fixture config, and a private `TERM_LLM_SERVE_TOKEN`. Use the same token in `TERM_LLM_JOBS_TOKEN` in the client environment. Do not put the token in a URL, definition, prompt, or logs. Anyone holding the Jobs bearer token can also submit local **program** jobs under the service user's permissions; do not expose or share it as a read-only token.

```sh
/absolute/path/to/term-llm serve jobs --host 127.0.0.1 --port 19002 --auth bearer
```

In the client shell set `TERM_LLM_JOBS_SERVER=http://127.0.0.1:19002`, or use `jobs --server http://127.0.0.1:19002 …`. The jobs-only listener defaults to `/`; `serve web jobs` co-hosts the Jobs API under `/ui` by default. If using a custom `--base-path`, include that prefix in the client URL. The jobs listener requires bearer authentication; there is no `--no-auth` mode.

## Create, trigger, and inspect

Save the following as `job.json` in the disposable setup. Replace both occurrences of `/absolute/path/to/fixture-workspace` with the same real, canonical workspace path. Place `observation.txt` in that workspace; to prove a real read, generate a fresh value and leave it out of the job instructions and all prewritten peer replies.

```json
{
  "name": "repo-inventory",
  "enabled": true,
  "runner_type": "llm",
  "runner_config": {
    "agent_name": "fixture-reader",
    "instructions": "Read observation.txt and report the recorded value.",
    "cwd": "/absolute/path/to/fixture-workspace",
    "provider": "ollama",
    "model": "fixture-model",
    "read_dir": ["/absolute/path/to/fixture-workspace"],
    "tools": "read_file",
    "max_turns": 4,
    "persist_session": false
  },
  "trigger_type": "manual",
  "trigger_config": {},
  "timeout_seconds": 20
}
```

```sh
term-llm jobs create --file job.json --json
term-llm jobs get repo-inventory --json
term-llm jobs trigger repo-inventory --json
term-llm jobs active --json
term-llm jobs runs repo-inventory --limit 10 --json
```

Creation stores a reusable definition; it does not start a manual job. The trigger returns a queued run object, not a final answer. Save its `id` as `RUN_ID` (`run_…`, not the job's `job_…` ID). In `jobs active --json` the corresponding field is `run_id`. The CLI returns single objects for creation, trigger, and run detail, and arrays for run lists and event pages.

```sh
term-llm jobs run events "$RUN_ID" --limit 200 --offset 0 --json
term-llm jobs run get "$RUN_ID" --json
# Only if this run should be stopped:
term-llm jobs run cancel "$RUN_ID"
```

While the peer holds the final reply after a read, the run can still be `running`. Its saved event page shows `tool_start` and `tool_end`, with a run-local call label (for example, `call-1`) and tool name in `data` and a success flag on `tool_end`. A successful tool event is not the final run outcome. After completion check `status` and `exit_reason` in `run get`, and read the final LLM text from `response` on success. Use `run get` and `run events` for cancellation, timeout, or failure details even after the run disappears from `active`. The CLI’s `--timeout` bounds each HTTP request, not the background run. If a mutation times out, inspect state before trying it again.

### Schedule and restart

- **Once:** create a separate definition with `"trigger_type":"once"` and `"trigger_config":{"run_at":"<future RFC3339 timestamp>"}`. Leave it enabled and do not trigger it manually to test scheduling. After the scheduler fires it, the definition is disabled. Use `jobs list --all`, `jobs get <name>`, and `jobs runs <name>` to inspect the definition and the separate scheduled run.
- **Cron:** use `"trigger_type":"cron"` and e.g. `"trigger_config":{"expression":"0 0 1 1 *","timezone":"UTC"}`; verify the next occurrence is outside your test window. `jobs trigger <cron-name>` requests a separate manual run; compare `next_run_at` with `jobs get <cron-name>` before and after. The manual request does not advance the cron schedule. As in pinned Go, run-now via the CLI is recorded as `trigger: "manual"`; an autonomous named run records `trigger: "schedule"`.
- The scheduler has one worker, disallows overlap on a given job, and does not retry a failed attempt. `jobs pause <name>` stops future scheduling; to stop work that is already running, cancel the run explicitly. The same job cannot be triggered again until its active attempt ends.
- To restart, stop the isolated server, then start it with the same disposable data and configuration directories. Inspect existing run IDs via `jobs runs`, `run get`, and `run events`. An interrupted in-flight attempt does not replay or resume its model conversation. On recovery, look for a terminal status and `exit_reason` (for example, `worker_lost` for a lost running worker). A new manual attempt requires a separate trigger. Restart is not a way to undo a completed read or retract data already sent to the peer.

## What the named job is allowed to do

- All of `agent_name`, nonblank `instructions`, canonical absolute non-root `cwd`, `read_dir: [cwd]`, `tools: "read_file"`, integer `max_turns` from 1 to 8, and explicit `persist_session: false` are required. The CLI accepts one JSON or YAML job object up to 64 KiB; the decoded named instructions are limited to 32 KiB. `tools` is a string, and `read_dir` is an array. Leaving out either is not consent.
- `agent_name` must identify an installed profile by its exact name. The named job does not fall back to an unnamed prompt. `provider` and `model` can be supplied explicitly as above, or selected through the effective installed profile and configuration. The named route is restricted to an explicitly configured `ollama` entry with type `ollama` or `openai_compatible` and a direct numeric HTTP loopback Chat Completions URL. Do not specify `proxy`, `api_key`, `headers`, or alternate `url` overrides: these are rejected, not forwarded. The worker reads a fresh configuration and installed profile for each dispatch. It receives only fixed `PATH`/`LANG`, `HOME`, the active config path, and the absolute XDG registry setting if supplied, never the service bearer or provider environment. The installed profile must declare `workspace: none` and explicitly enable `read_file`; the job's `read_dir: [cwd]` provides the only workspace permission. The current provider/model allowlists and applicable agent preferences still apply at execution; a submitted job cannot override them. No interactive prompt or previous approval is used as a grant. Permission is limited to the selected read tool inside the named job's workspace, not the server's launch directory or any extra roots.
- Native `read_file` accepts workspace-relative paths. Hidden and traversal components, links, special files and nested mount crossings are not allowed. The workspace cannot contain the service working directory and must be physically disjoint from the service home, XDG config root and private store; the active configuration is not readable through the job. Source files are bounded to 1 MiB. Use line ranges or pagination for larger excerpts. Native `read_file` results are sent back only as paired tool results. The runner allows at most eight provider requests (including the final answer), at most eight tool calls, and 16 KiB of response text. The configured turn limits can lower the request cap. The scheduler also enforces the job’s `timeout_seconds`. Tool progress excludes raw paths, arguments, and file contents. `turn_count` counts complete replies, including a completed provider refusal. A refusal fails the run without storing refusal text or partial output. A truncated or cancelled exchange does not count as a completed turn. Usage totals require a positive input/output pair on every turn and no unfinished request; otherwise the terminal event omits unmeasured totals and v2 run fields can show their zero defaults. The job definition and its run output/events are stored privately in the v2 jobs store (`$XDG_DATA_HOME/term-llm-blood/jobs.sqlite3`, or `~/.local/share/term-llm-blood/jobs.sqlite3`). `persist_session: false` means **no chat session**, not no job history. Do not submit sensitive instructions or give a job a workspace with secrets.
- Named jobs do not support writes, shell, model-spawned tasks, additional tools, extra read roots, environment overrides, named session reuse, progressive scripts, or job notifications. Unsupported runner fields are rejected, rather than ignored. A short definition validation reason is shown alongside HTTP 400 for the native HTTP listener at `127.0.0.1`; an invalid profile, route, or workspace at execution is instead a failed run, visible in `run get`. Local program jobs and unnamed text-only Ollama jobs are unchanged. This is the narrow native subset of the Go v2 contract, not support for all Go runner capabilities.

## Verify on disposable fixtures

Use absolute binary paths. These commands start isolated services and synthetic loopback peers only; none needs a live model or profile.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b7a_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done

GO=/absolute/path/to/pinned/go/term-llm
B6C=/absolute/path/to/accepted/B6c/term-llm
python3 -B tests/b7a_parity.py "$GO" go
python3 -B tests/b7a_parity.py "$B6C" b6c
python3 -B tests/b7a_parity.py "$BLOOD" b7a
```

The positive comparison uses the same canonical named-job definition against pinned Go and the candidate: an installed-only marker must reach the peer, and an independent withheld workspace value must appear first in a real paired read result and then in the final answer. Accepted B6c is the negative control: the definition must be rejected without inference. This comparison checks those shared behaviors, not identical tool inventories or failure semantics.
