# B7b — queue a detached installed worker from local Web chat

B7b connects the local, bearer-authenticated installed-agent Web mode to the native B7a scheduler. `queue_agent` returns a receipt once a run has been admitted, not when the worker finishes. Keep using the original chat while it runs. A completion notice is optional; `wait_for_jobs` reads the recorded result by exact run ID. No new YAML keys, public Jobs endpoints, or browser patches are needed.

## Set up a disposable instance (Linux x86-64)

Use a private, disposable home, XDG config/data directories, and a dedicated physical workspace with only synthetic files. Keep the configuration and chat/job stores outside the workspace, and the workspace outside the disposable home and XDG directories. Enable session storage for this profile and use an explicitly configured `ollama` entry on a numeric IPv4 HTTP loopback Chat Completions endpoint, with no credentials, custom headers, or proxy. The offline fixture uses a synthetic peer; do not point it at a real provider.

For a peer listening at `127.0.0.1:19001`, use the existing config schema:

```yaml
default_provider: ollama
provider_discovery: config
providers:
  ollama:
    type: openai_compatible
    model: parent-model
    allowed_models: [parent-model, worker-model]
    base_url: http://127.0.0.1:19001/v1
skills:
  enabled: false
sessions:
  enabled: true
```

Install `fixture-parent/agent.yaml` and `fixture-worker/agent.yaml` in the disposable user registry (`$XDG_CONFIG_HOME/term-llm/agents`, falling back to `$HOME/.config/term-llm/agents`). An explicit config path does not move the registry. Each directory must match its manifest `name`. Use a nonblank, literal `fixture-worker/system.md`, for example `Use only the allowed reader to inspect the assigned file and report its contents.`

`fixture-parent/agent.yaml`:

```yaml
name: fixture-parent
provider: ollama
model: parent-model
allowed_models: [ollama:parent-model, ollama:worker-model]
tools:
  enabled: [read_file, queue_agent, wait_for_jobs]
spawn:
  allowed_agents: [fixture-worker]
  max_parallel: 1
  max_depth: 1
  timeout: 20
  agent_models:
    fixture-worker: ollama:worker-model
```

`fixture-worker/agent.yaml`:

```yaml
name: fixture-worker
provider: ollama
model: worker-model
allowed_models: [ollama:worker-model]
max_turns: 4
workspace: none
tools:
  enabled: [read_file]
```

The parent must explicitly enable `read_file`, `queue_agent` and `wait_for_jobs`, set positive `spawn.max_depth` and `spawn.max_parallel`, and allow the exact installed worker name. A default, a deny-only tool list, or a browser approval cannot add authority. The worker must also explicitly enable `read_file`; provider, parent, and worker model allowlists and existing preferences still apply. `workspace: none` prevents an independent workspace grant to the worker; it does not itself grant reads. The sole worker read grant is the approved native `read_file` scope. The worker does not inherit the parent transcript, attachments, or approvals.

Set `TERM_LLM_CONFIG` to the absolute disposable config path and set a private `TERM_LLM_SERVE_TOKEN`. From the dedicated workspace:

```sh
cd "$WORKSPACE"
/absolute/path/to/term-llm serve web --host 127.0.0.1 --port 8080 \
  --base-path /chat --auth bearer --agent fixture-parent --approval prompt \
  --read-dir "$(pwd -P)"
```

Do not add `jobs` to this command. Mixed installed-agent Web/Jobs mode and untrusted mode are not supported. The model cannot select a different workspace, authorize itself, or widen the fixed root. The bearer token is for connecting to the listener, not consent to run tools. Enter it in **Server token** at `http://127.0.0.1:8080/chat/`, not in the URL or prompt.

## Queue, approve, and continue

1. Put a fresh random marker in `observation.txt`; keep the marker out of prompts and attachments if you want to prove a real read. Ask: “Queue `fixture-worker` to read `observation.txt` and report its contents. Notify this chat when it finishes. Give me the exact run ID without waiting.”
2. Review **Allow background worker fixture-worker to run?** and approve only the worker, model, task, workspace and limits displayed. That first decision does not authorize workspace reads. Review **Allow background worker fixture-worker to read the workspace?** separately. It shows the exact physical read root and `read_file` as the only tool. The task may name a single file; the permission is bounded reads within the displayed root, not a single-file allowlist. There is no per-file prompt after admission, and read contents go to the configured model. Deny either dialog if the scope is too broad. Both decisions are one-time and precede admission; neither is a remembered or transferable grant.
3. The `queue_agent` result is a receipt `{job_id, run_id, agent_name}` for the actual background run. It is not evidence that the worker started, read the file, or succeeded. Save the `run_id` (`run_…`, not `job_…`) and keep the original chat URL. The parent can finish this response and take another turn while the worker is still running. Do not ask the parent to wait in the queueing turn if you want an immediate reply.
4. If `notify_when_done` was true, reopen or refresh the original chat after the run becomes terminal to see the notice. If it was omitted or false, don't expect a notice. Publication means one durable card is available in that chat's history, not that a live push occurred or someone read it. The card reports the scheduler's status and exact run ID without raw worker output. It does not start a model turn, and its text is not a command or a grant. It is not delivered to another chat or any external channel.
5. In the same chat ask: “Use `wait_for_jobs` with `run_ids: [\"<the run ID>\"]`; report the stored status and full response. Do not queue anything.” The exact lookup returns a result array with run and job IDs, scheduler status, and the stored `response` on success, or failure details such as `exit_reason` when present. The foreground wait is bounded: if it returns a still-active status, ask for the same ID later. This lookup does not launch a worker, refresh its deadline, authorize a read, or retrieve a different chat's run.

## Disconnect, stop, or recover

- Reload the same `/chat/chat/<number>` page to reconnect. Don't resend the launch prompt just because the stream disconnected. Reloading alone does not approve a pending dialog. Once the run is admitted, a disconnected tab does not stop it.
- The composer's **Stop** targets the foreground parent response, including a foreground wait. It is not a cancellation control for an admitted run. While an approval is pending, use **Deny** to decline; see the B6a guide for cancellation of the parent response when the modal blocks **Stop**. Neither a successful parent answer nor its cancellation changes a detached worker's terminal outcome. No cancellation can undo a read already performed.
- To recover saved state, reopen the original chat with the same installed profile, config and physical workspace, using the same disposable stores. An already completed run is read from storage, not executed again. An interrupted worker is not resumed or retried on server restart. Use the exact run ID to distinguish `failed`, `cancelled`, or `timed_out` from a success. If no notice appears, check the stored status instead of guessing whether it succeeded or queueing a replacement. Opt-out, nonterminal runs, and notification delivery are separate from the result itself.

## Boundaries and verification

This is not a general-purpose job console, a public Jobs/Program API, or a new CLI behavior. There is no shell, write, recursive delegation, arbitrary agent path, arbitrary provider selection, or external notification delivery. Existing text-only Web chat, B6c `spawn_agent`, and manual B7a jobs retain their own workflows.

- `queue_agent` requires `agent_name` and a nonblank `prompt` (at most 4,096 UTF-8 bytes). Optional `cwd` and `model` only assert the pinned physical root and exact qualified model (`ollama:worker-model` above); they cannot change them. Optional `timeout` takes an integer from 10 to 3,600 seconds in the familiar Go schema, but the actual worker limit is at most 30 seconds, further reduced by the profile or a shorter request. The dialogs show the effective limit. `notify_when_done` defaults to false; `label` is a short display label, not an instruction. Each parent response can attempt one delegation, either queue or synchronous spawn.
- The worker gets at most eight model requests and eight read attempts, subject to the installed profile and B7a native bounds. It can read only eligible workspace-relative paths: hidden paths, traversal, links, special files and nested mount crossings are rejected. Use a private workspace and stores; do not rely on transcript or result handling to redact file contents.
- Use `wait_for_jobs` alone in its tool round and prefer `run_ids`. An owned one-off `job_id` can also be looked up; it is not a lookup of arbitrary manual jobs or a wildcard for another chat. A wait accepts up to eight distinct IDs and spends at most five seconds waiting for unfinished runs. Split a batch if its results exceed the tool's bounds rather than accepting a truncated substitute for the exact response.

The private scheduler runs one worker at a time, with at most 64 unfinished assignments per store and 64 subscribed jobs per chat. It rejects excess admissions rather than dropping older notices. The named worker's complete answer is bounded to 16 KiB. The per-user `term-llm-blood/web-jobs-*.sqlite3` store under `$XDG_DATA_HOME` (default `$HOME/.local/share`) is keyed by the config path, parent and workspace. It retains the assignment, runner settings, exact result, consent binding and publication metadata. This is separate from both the manual jobs store and the Web chat transcript. The UI may retain the parent’s own quotations of a result. Do not put secrets in any of these inputs.

A notice is projected from the scheduler journal on transcript load, not injected into model history. The pinned UI's expanding card uses the stock “What the agent was told” label; here the text is informational for the operator, not an automatic agent turn. Startup marks orphaned queued and running work as failed/interrupted, without executing either again. As in B6, a first chat turn that never commits (for example, losing the server after admission but before the parent can answer) has no saved chat to reopen. Admission and the later foreground reply are separate transactions; do not infer from a missing reply that no work ran.

Run the executable tests from the standalone source directory. Use the absolute path of the candidate executable, Python Playwright, and system Chromium for the browser test. The fixtures use the real embedded Go frontend, a short private `/tmp` directory, and disposable loopback services and stores. Do not point them at a live home or provider.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b7b_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The browser acceptance is a real read, not a scripted result: the worker is held unfinished while the parent receives the real run ID and can continue; a fresh file value reaches the worker through a paired native read and appears in the later exact result. Check the original chat for one terminal notice with opt-in, no notice elsewhere or on opt-out, and no duplicate notice or worker execution on reopen. Treat readback after a process restart and cancellation/failure as separate checks from normal foreground completion.

The pinned Go comparison uses the queue receipt, exact wait result, and structured `job-notice` / `job_notification` transcript entry as its reference. Go registers both tools as default-enabled built-ins, subject to the effective tool configuration, and `serve web jobs` wires them to its co-hosted Jobs API. B7b requires explicit installed-profile opt-in and uses a private scheduler instead. Go's broader Jobs configuration and its ability to start or steer a model turn on notification are not promises of parity for this local read-only route. The pinned Go proof uses a startup `--read-dir` grant for that disposable root and observes one automatic notification continuation. B7b instead requires the two explicit decisions for each launch and performs no inference on notification. The earlier B7a Web executable rejects the same forced queue call; that negative control does not substitute for the positive Go run.

```sh
GO=/absolute/path/to/pinned/go/term-llm
B7A=/absolute/path/to/accepted/B7a/term-llm
python3 -B tests/b7b_parity.py "$GO" go
python3 -B tests/b7b_parity.py "$B7A" b7a
python3 -B tests/b7b_parity.py "$BLOOD" b7b
```
