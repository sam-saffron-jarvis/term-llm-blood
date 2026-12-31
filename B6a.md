# B6a — installed agents and one-time browser approvals

B6a adds an opt-in, read-only agent mode to Blood's **local** Web UI. It uses the existing Go browser frontend; the Blood server runs the agent, checks approvals, and dispatches native tools. It does not start the Go server or run a CLI subprocess to answer the browser. Ordinary `serve web` without an agent still opens at `/ui/` and is text-only: type a prompt, press Enter, and reload the saved `/ui/chat/1` conversation without sending the prompt again. No new defaults or YAML keys are needed.

## Start an agent

Use a private, disposable home and a dedicated workspace containing only material you intend to share with the agent. Use an **installed name** from the user agent directory, not a directory path, a built-in or search-path agent, a repository-local profile, or a name supplied by the browser. The per-user location is `$XDG_CONFIG_HOME/term-llm/agents/NAME/agent.yaml` (or `~/.config/term-llm/agents/NAME/agent.yaml`), with optional `system.md` beside it. The agent mode uses the existing installed chat instructions and tool policy. The installed manifest must select a local tool surface with its existing enabled or disabled list. As in chat, a deny-only list selects its complement, and preferences are ceilings, not grants. The effective list must include at least one eligible reader: `read_file`, `glob`, or `grep`. Existing policy can narrow this set but cannot add powers. This mode supports the canonical `ollama` route to a local Chat Completions-compatible endpoint (the offline fixture uses `http://127.0.0.1:<port>/v1`). It does not send requests to a non-loopback provider.

From the workspace, with a bearer token already set privately in `TERM_LLM_SERVE_TOKEN`:

```sh
cd "$WORKSPACE"
/absolute/path/to/term-llm serve web --host 127.0.0.1 --port 8080 \
  --base-path /chat --auth bearer --agent NAME --approval prompt \
  --read-dir "$(pwd -P)"
```

`--read-dir` is required exactly once for this mode. It must be the canonical absolute path of the physical launch directory; merely starting in a repository does not grant access. Model file paths are relative to that root (for example `notes.txt`); `glob` and `grep` can search the scoped root with `.`. The workspace and installed agent are fixed at startup. The root must be disjoint from the private Web store. The startup name, but not the installed instructions, is present in the shell before bearer login. This mode does not run without auth, does not enable tools on the stateless Chat Completions API, and does not combine with separately selected API or Jobs platforms. Supplying a token authorizes access to this local server, not an individual tool call. Do not put it in a URL or prompt.

## Approve, deny, or reconnect

1. Open `http://127.0.0.1:8080/chat/` in a fresh browser context. Enter the server token in the frontend's **Server token** field and connect. Ask the named agent to inspect a file in the workspace that you have not pasted into the prompt.
2. Review the tool and target in the dialog. **Approve** authorizes just that call with **Allow once**. **Deny** skips that call without opening or writing the target and sends a denial result back to the provider. **Deny does not cancel the response**: the provider can answer or request another tool. Neither choice grants future access, and configuration cannot substitute automatic approval.
3. Closing or reloading a tab detaches its stream; it does not cancel the response or decide the request. Reload `/chat/chat/<number>` to reattach to the same response and pending approval without resending the prompt. The run can finish with no tab attached if no further decisions are needed.
4. After completion, reload and send another prompt in that conversation. The server keeps the same session and agent and uses its saved context for continuation. Reload does not execute historical calls again or restore approval grants. Approved read results go to the configured model as tool results and can be retained as conversation context; use private storage and do not use confidential files.

### Cancel a response

Outside the approval dialog, use the composer’s **Stop** button when it is available. While the dialog is open, the pinned frontend offers only **Deny** and **Approve**. It blocks **Stop**, and Escape does not dismiss it. Do not approve a call to get to **Stop**.

To cancel while a decision is pending, use a separate HTTP client. With the example `/chat` mount, include `Authorization: Bearer <token>` on every request:

1. If you only have the number `N` from `/chat/chat/N`, send `GET /chat/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1&selected_session=N`. Use `selected_session.id` as `{sid}`.
2. Send `GET /chat/v1/sessions/{sid}/state`. Use `active_response_id` as `{rid}` for the response you intend to stop.
3. Send `POST /chat/v1/responses/{rid}/cancel` with an empty body or `{}`.

The active run acknowledges `cancelling`, then emits `response.cancelled`. Cancellation while the call is still pending prevents dispatch and sends no denial result to the provider. It cannot undo a call already executed.

The 120-second deadline starts with the response, includes time waiting for approval, and does not reset on reload. Expiry ends the run without granting a pending request. Pending decisions and replay are in memory only; restarting the server does not resume an unfinished run.

### Scope and history

The agent loop supports streaming Chat Completions on the numeric IPv4 loopback route, at most eight tool rounds (or a smaller positive chat limit), and up to 64 one-time decisions per response. A tool result is bounded to 48 KiB. Visible dialogue and screened, bounded tool history use the private Web store; session storage disabled in YAML uses memory only. The default screen can omit oversized results or likely sensitive material, but is not a guarantee of redaction.

Recovery uses the ordinary session state and response snapshot/replay endpoints. A decision is a bearer-authenticated `POST /v1/sessions/{sid}/approval` under the base path, tied to the outstanding approval and its owning response. Repeated submissions do not dispatch a second action; a stale or foreign approval cannot authorize a new one. Opening the dialog, refreshing the page, and merely advertising a tool to the provider do not execute that tool.

## Offline verification (Linux x86-64)

From the standalone port, run the new executable tests with an absolute binary path. Run the browser test in the campaign Python environment with Playwright and `/usr/bin/chromium`. The scripts own their disposable home, stores, workspace, synthetic loopback provider and cleanup; no live accounts or model calls are used.

```sh
BLOOD=/absolute/path/to/blood/term-llm
for test in tests/test_b6a_*.py; do
  python3 -B "$test" "$BLOOD" || exit 1
done
```

The browser proof uses the unmodified embedded frontend, not mocked browser endpoints. Look for the exact session and response to survive reload while approval is pending, an actual one-time file read, the matching call and result on the provider wire containing fresh random file content, and that content in the visible answer. Continue on the same agent/session after reload. A separate denial must produce no filesystem open or write for the denied target. The text-only control must still generate exactly one provider POST with no tools.

Run the Web HTTP comparison with the pinned Go executable and the accepted B5b executable, then compare B5b's native terminal controls:

```sh
GO=/absolute/path/to/pinned/go/term-llm
B5B=/absolute/path/to/accepted/B5b/term-llm
python3 -B tests/b6a_parity.py "$BLOOD" b6a
python3 -B tests/b6a_parity.py "$GO" go
python3 -B tests/b6a_parity.py "$B5B" b5b
python3 -B tests/test_b6a_controls.py "$B5B" --b5b
```

The scope test verifies distinct approvals for native glob and grep in a single response and reopens the screened history across process restart. It also checks that a different workspace or ordinary web mode cannot reopen the agent session.

The positive HTTP comparison checks recovery, paired provider follow-up and same-session continuation on B6a and Go. Pinned Go can prompt **Allow workspace access?** before a read; the comparison chooses its non-remembered workspace option. Blood asks for a single operation even inside its configured root. Go can also offer broader choices on file prompts. The Go test uses its dedicated workspace mode and pins the default agent too. It observes additional advertised tools (manage_workspace, read_url, web_search) but never calls them. Go uses a different durable response cursor after completion. The B5b Web comparison checks rejection of the named-agent request before any provider POST. B5b's terminal profile consent can permit a scoped read without a separate prompt; its native write denial is a separate action boundary. Neither comparison substitutes for the Chromium run against Blood.

## Not included

No uploads, child agents, delegation, code or shell execution, write or edit tools, web search, browser-driven trust changes, remembered approvals, shared or non-loopback deployment, or change to terminal consent and permissions. This is not a general port of Go's web policy settings or project selection.
