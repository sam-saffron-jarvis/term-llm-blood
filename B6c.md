# B6c — delegate to a named worker in local Web chat

B6c adds one bounded `spawn_agent` call per parent response in the bearer-authenticated, installed-agent Web mode. The existing Go frontend displays the approvals and activity. The standalone server resolves the installed profiles, runs the worker natively against the same configured loopback Chat Completions endpoint, and gives the parent the worker's result as a tool result. This path does not run a CLI or Go helper. Ordinary Web chat, the stateless API, and terminal delegation are unchanged.

## Set up the parent and worker

Use a dedicated workspace and a private home and session store outside it. Install both agents under `$XDG_CONFIG_HOME/term-llm/agents/` (or `~/.config/term-llm/agents/`), each in its own directory with `agent.yaml`. Give the child a nonblank `system.md` containing its own role, for example `Read only the approved file and report the requested line.` The parent’s `system.md` is optional. Use installed names, not paths, built-ins, or repository-local profiles. Use the preconfigured `ollama` provider with its loopback Chat Completions route. The following are example **existing** manifest keys for two synthetic models; the offline fixture configures its own peer and does not use a real model.

`agents/repo-parent/agent.yaml`:

```yaml
name: repo-parent
provider: ollama
model: parent-model
allowed_models: [ollama:parent-model, ollama:worker-model]
tools:
  enabled: [read_file, spawn_agent]
spawn:
  allowed_agents: [repo-worker]
  max_parallel: 1
  max_depth: 1
  timeout: 20
  agent_models:
    repo-worker: ollama:worker-model
```

`agents/repo-worker/agent.yaml`:

```yaml
name: repo-worker
provider: ollama
model: worker-model
allowed_models: [ollama:worker-model]
max_turns: 3
tools:
  enabled: [read_file]
```

The parent must explicitly enable `spawn_agent` and have a nonempty exact target allowlist and positive `spawn.max_depth` and `spawn.max_parallel`. The parent and child must share at least one permitted reader. Existing `agents.preferences` and allowlists still apply; browser consent cannot override them. A preference cannot add a target, widen a model allowlist, or increase the installed worker budget. Unlike unrestricted Go defaults, a missing or empty manifest `allowed_agents` does not authorize delegation here. The worker uses the parent's configured model for that target in `spawn.agent_models` if present, otherwise the worker's effective configured model, otherwise the inherited local parent model. The parent and worker model policies and the provider's literal model allowlist must all admit the worker selection. If the model requests an explicit `model` in the tool call, it must be the exact qualified selection (`ollama:worker-model` in this example), not an independent routing choice.

Start from the workspace with a bearer token set privately in `TERM_LLM_SERVE_TOKEN`. Use the physical launch directory as the one `--read-dir`; starting in a repository alone does not grant access.

```sh
cd "$WORKSPACE"
/absolute/path/to/term-llm serve web --host 127.0.0.1 --port 8080 \
  --base-path /chat --auth bearer --agent repo-parent --approval prompt \
  --read-dir "$(pwd -P)"
```

## Delegate and reconnect

1. Open `http://127.0.0.1:8080/chat/`. Enter the token in **Server token**, not in a URL or prompt. Ask the parent to inspect a file and delegate a separate, specific file read to `repo-worker`. Keep the worker file's contents out of the prompt and attachments if you want to verify that the child actually obtained them by reading.
2. A parent file read has its own approval. For delegation, review the named worker, selected model, workspace and task in the separate approval dialog. **Approve** is permission to run this worker once, not permission for it to read any particular file. **Deny** prevents launch. The parent can report a declined or failed tool without the worker having run.
3. While an approved worker runs, expand the tool group and `spawn_agent` row to see its observed activity. Reload the same `/chat/chat/<number>` page to reconnect without sending the prompt again. The same in-flight response continues; reload does not launch a second child, decide a pending prompt, or extend a deadline. The child pauses on its own one-time approval before executing a scoped read. Check the operation and target and approve only if intended. Denying a child read leaves the file unopened by that call and is not a successful worker result.
4. The parent receives the bounded worker answer as the result of the original `spawn_agent` call and can report it in the final reply. Reopen the same page to see the parent's retained dialogue and spawn history. A completed spawn's activity is history, not a live worker or an authorization. No new inference or new read happens on reload; send another message to continue the parent session.

### Stop or time out

Use the composer's **Stop** while it is available. The pinned frontend's approval dialog blocks **Stop**. Do not approve just to dismiss it. For cancellation while a decision is pending, use a separate HTTP client with `Authorization: Bearer <token>` on each request:

1. For the number `N` in `/chat/chat/N`, get `/chat/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1&selected_session=N` and read `selected_session.id`.
2. Get `/chat/v1/sessions/{sid}/state` and read `active_response_id`.
3. Post `{}` to `/chat/v1/responses/{rid}/cancel`.

This stops the parent response and its active worker; an undecided request does not become a grant. The worker budget is at most 30 seconds, or a shorter configured positive `spawn.timeout`, and includes its pending approvals. The existing 120-second outer response budget still applies. The server continues servicing recovery and cancellation while waiting for decisions or provider data. A synchronous native read is cooperative (at most a three-second budget, clipped to the remaining deadline); a stop during it is checked again before sending results. A timeout or unavailable worker is not a completed result. A failed spawn does not imply the parent response failed: the parent can continue with an error result if its outer budget remains. Neither cancellation nor timeout can undo an already completed read or retract data already sent to the peer.

## Scope and retention

- The parent may request `spawn_agent` as the only call in a tool round. One attempt consumes that response’s delegation slot, even on denial. Required inputs are `agent_name` and a nonblank `prompt` of up to 4,096 UTF-8 bytes; `label` and exact `model` are optional. There are no browser `wait`, `timeout`, background or working-directory arguments.
- The worker has up to five provider requests (including the final answer), four read rounds and eight read attempts, further bounded by positive worker `max_turns` and preferences. The child conversation rejects replies above 16 KiB; results returned to the parent and stored in history use the continuity privacy screen, which replaces text over 2,048 bytes or suspected secrets with an omission notice. Keep assignments and answers concise. No raw assignment is saved in the historical spawn call.
- The worker's supported readers are the intersection of parent and worker policy and the parent's already-scoped native workspace access. It cannot expand the root or select its own working directory. Approval is separate for each child operation; parent read approvals are not inherited or remembered. The worker is read-only: no recursion, writes, shell, scripts, external services, or arbitrary provider selection.
- The child's model receives its own installed instructions and the delegated prompt, not the parent transcript or the original attachment payloads. The parent can still use its own B6a readers and B6b attachments. A parent model can copy material it already saw into the delegated prompt, so review the exact task before approving. The parent's transcript and tool history can retain screened results or quotations; use private storage and do not rely on screening as redaction.
- `spawn_agent` is synchronous with respect to the surrounding parent tool round, not with respect to the browser connection. There is no detached worker, worker control or resume API, automatic wakeup, separate child transcript to reopen, or background job UI. A configured concurrency/depth greater than one does not enable additional workers or recursion here. The local deadline is not Go's `wait`/`timeout` collection semantics. The server does not resume the worker after a process restart. Live state and pending consent belong to the running process; saved parent history follows the Web session store settings. Refresh does not restore an attachment whose B6b retention window has expired.

## Reproduce locally (Linux x86-64)

From the standalone port, use absolute executable paths. Python Playwright and `/usr/bin/chromium` are required for the browser test. The tests create a disposable home, store, workspace, short private directory under `/tmp` and a synthetic loopback peer. Do not point them at a live profile or provider.

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b6c_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The Chromium proof should show two distinct parent/child models on the provider wire, no child launch before browser approval, in-flight child activity across reload, a distinct approved native child read containing a fresh value, that value in the paired result received by the parent, and a visible parent answer that uses it. After a second reload, check that the historical activity remains and request counts stay unchanged until Send. The browser also exercises **Deny** and **Stop** on separate runs. Lifecycle controls should distinguish denial, cancellation, timeout and unavailable targets from success, without stale decisions authorizing a later operation.

Run the executable comparison separately. It uses the pinned Go executable as a positive reference for named delegation and paired results, and accepted B6b as a negative control for Web delegation. It does not establish identical life cycles or permission prompts in Go and Blood.

```sh
GO=/absolute/path/to/pinned/go/term-llm
B6B=/absolute/path/to/accepted/B6b/term-llm
python3 -B tests/b6c_parity.py "$GO" go
python3 -B tests/b6c_parity.py "$B6B" b6b
python3 -B tests/b6c_parity.py "$BLOOD" b6c
```

For the pinned Go workspace dialog in the disposable comparison, choose **Allow this session**, not **Always allow**. In the pinned Go comparison this session grant covers both reads, and there is no separate launch decision. Go exposes additional tools that the synthetic peer never invokes. A workspace grant is not the per-operation consent required by this port. The Chromium candidate test above is the check for those real browser decisions; the comparator is not a substitute for it.
