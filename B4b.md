# B4b: Code Mode host bridge in native Blood chat

## Enablement

Start a fresh interactive `term-llm chat @NAME` with a named installed
user profile. Before the first model turn, type `/profile code` directly and
review the terminal consent. The screen lists the profile's effective direct
tools, the three cell controls, the tools available inside JavaScript, and
`swarm.run` only when eligible. `y` grants this conversation only; Enter, Esc,
resize, interruption, or an incomplete disclosure do not grant it. No tool
runs just because the grant is enabled. `/profile status` reports the grant.
If a legacy startup grant is offered, decline it first. The bridge requires a
named installed user agent, not a built-in role, alternate registry, or arbitrary
path. This is an interactive Blood feature, not a change to `ask` or Go.

Use the existing `tools.enabled` and `tools.disabled` fields, not new YAML.
For `/profile code` only, `spawn_script` selects the full Go lifecycle group:
`spawn_script`, `wait_script`, and `cancel_script`. Any nonempty manifest or
preference allowlist must include `spawn_script`; listing the other two is
optional. A deny-only list uses its existing complement. Explicitly disabling
**any** of the three controls in the manifest or preferences vetoes the entire
bridge. A declaration of `spawn_agent` is separately required for teams.
For example, an installed profile can list `spawn_script`, `spawn_agent`,
`read_file`, `write_file`, `edit_file`, `glob`, `grep`, and `shell` without
adding custom tools or lifecycle entries. Shell is never a JavaScript binding.

Effective profile preferences and explicit denials still narrow the surface. An explicit
`--tools` selection (including `none`), an explicit MCP selection, a one-shot
startup prompt, and restored history do not obtain the installed-profile
bridge. Profiles with no tool selection cannot opt in. `/profile on` remains
the B4a-only grant. If it is already active, turn it off before requesting
`/profile code`. `/code JS` remains the existing local evaluator, and
`/code on` does not grant the bridge.

`/profile off` revokes both grants, while `/code off` revokes the bridge and
leaves direct B4a tools enabled. Clearing or starting a chat, successfully
switching conversations or model routes, and exiting revoke the bridge.
Revocation discards private bridged cell state and stops its pending team work;
no grant is restored from history. Disabling B4a does not delete real data.

## JavaScript API

Pass an async JavaScript function body to `spawn_script`. For example, with
an allowed `read_file` tool:

```js
const names = Object.keys(tools);
const descriptors = await describeTools(["read_file"]);
const result = await tools.read_file({ path: "notes.md" });
if (result.isError || result.timedOut) throw new Error(result.text);
return { names, descriptors, text: result.text };
```

`describeTools()` lists all admitted descriptors (`name`, `description`,
`inputSchema`); pass an array to request specific names in that order.
Ordinary calls return `{text, isError, timedOut}`; transport and authorization
failures can reject. The native parent rechecks the live grant, dispatches the
actual ordinary tool and returns its result to the isolated QuickJS child.
The bridge does not interpret JavaScript source as a tool request.

Host calls are serialized within a cell. Ordinary workspace reads use the
same native checks as direct reads; the JavaScript grant cannot add roots.
Only the outer cell call and the resulting cell receipt enter provider replay;
intermediate data can still be deliberately emitted by the script.

The bridge can expose `read_file`, `glob`, `grep`, `write_file`, `edit_file`,
eligible declared profile custom JSON tools, and eligible B4a skill and
session tools. It does not expose the cell-control tools, shell, memory
fragment tools, arbitrary MCP, or the direct worker lifecycle. File calls
stay within the ordinary workspace policy and approved scope. A write or edit
and each eligible custom script, skill disclosure, or session disclosure need
separate terminal approval of the exact call. Custom script disclosure pins
the approved bundle source. Supported custom tools use bundle-relative Python
scripts with `call: json`, validated input and the existing restricted
environment. `then`, `constructor`, `prototype`, board and control names are
not available as ordinary JS tools. `activate_skill` and `read_skill_resource`
are limited to selected installed skills and their listed text references.
`session_search` and `session_read` require session history enabled in the
profile and a suitable absolute `--session-db` with the Go-compatible schema;
only permitted excerpts for that profile are available.
Approved scripts run with the user's OS permissions, not in the QuickJS sandbox. Results can reach the selected
provider; approve only material you intend to disclose. JavaScript itself has
no direct filesystem, network, process, shell, imports, or recursive cells.

## Native teams

When the profile declares `spawn_agent` and its native route and ceilings
permit a team, JavaScript can request real concurrent workers:

```js
return await swarm.run({ agents: [
  { agent: "developer", prompt: "Post one observation on the shared board." },
  { agent: "developer", prompt: "Read the board and summarize what you find." },
] });
```

Approve each launch separately in the terminal. The exact arguments and the
resolved worker scope are shown before launch. The API accepts `agents` and an
optional top-level `model` (`chatgpt:MODEL-EFFORT`); each row accepts
`agent`, `prompt`, `count` (a positive integer, default 1), and `model`. A row pin overrides the top-level
pin. Pins must select an exact native ChatGPT model and effort allowed by the
existing route and worker policy; omission uses the launch-pinned parent model
and effort. Named installed or built-in worker profiles must pass ordinary
worker resolution. Teams have two to eight workers, subject to the lower
profile parallel and swarm ceilings, and share one board. The default individual
limit is three. A `swarm_run` denial vetoes this API, but its availability does
not require the legacy `swarm_run` grant. Only one JS team may await collection
at a time. Individual launches and team work cannot run concurrently. The
native team has a 125-second deadline and its only tools are `board_read` and
`board_post`. JavaScript cannot grant a worker a workspace, builder tools,
arbitrary provider routing, wake or steering options. Unsupported keys or pins are rejected rather than
ignored. `swarm.run` is not an entry in `tools`.

The JavaScript result is a typed terminal receipt with team status and a
`members` array containing per-worker identity, route, status and bounded
output. Oversize receipts can omit output with an explicit `output_omitted`
flag. A denied or invalid launch rejects rather than impersonating a result.

## Cells, observations, and limits

`spawn_script` returns a cell receipt. Use its `cell_id` with `wait_script` to
observe a yielded or running cell and with `cancel_script` to stop it. A
zero-wait poll cannot admit host calls; give a positive wait for the parent to
service them, and allow enough time for any approval. Observation expiry is
not cancellation; another positive wait can continue the same cell without
starting its effects again. A pending team is resumed by its cell, not by a
script-supplied team handle. A launch must be approved within the positive
observation window. Once admitted, ordinary host calls and their terminal
approvals are synchronous: they can outlast `max_wait` and are subject to
cooperative turn, cell and tool deadlines, not a promise of instant preemption.
A wait may also be shortened by the turn or cell deadline.
Cancellation, timeout, and revocation do not undo changes already applied by a
real tool. Pressing Esc during an active `wait_script` for an approved team
stops the team and abandons the cell. The failed turn shows the cell ID and
`outcome_unknown` even though its terminal receipt has been consumed. No
team is replayed. Check actual effects before requesting any new action.
A terminal receipt is collected once, not a persistent result stream.

`load(key)` reads cell state; `store(key, value)` stages a JSON value (`null`
deletes). Staged changes merge only after successful cell completion. Cells
that fail or are cancelled discard staged changes. The bridge store is
separate from the legacy `/code` store. The runtime bounds each cell to 2
seconds of evaluation excluding valid awaited host calls and a 180-second
absolute ceiling; at most eight bridge cells can be live. Bridge budgets are
up to 16 calls per cell, 8 KiB per request frame, 16 KiB per reply, and 64 KiB
in total reply bytes. Admission reserves space for a worst-case reply. The
roster is limited to 64 entries and 64 KiB including the hidden team entry.
Ordinary result text can be clipped at 8 KiB or earlier for JSON escaping;
look for ` [truncated]` before parsing structured text. Cell output is at most
32 KiB and `max_output_tokens` can clip it further (`output_limited`); clipped
bytes are not paginated. State is bounded to 64 KiB. Existing chat round
limits still apply. This is not full Go Code Mode parity.

## Verification

Run the PTY journeys against an integrated Linux x86-64 executable:

```text
python3 -B tests/test_b4b_tools.py /absolute/path/to/term-llm
python3 -B tests/test_b4b_teams.py /absolute/path/to/term-llm
python3 -B tests/test_b4b_controls.py /absolute/path/to/term-llm
python3 -B tests/test_b4b_pending.py /absolute/path/to/term-llm
python3 -B tests/test_b4b_disclosure.py /absolute/path/to/term-llm
python3 -B tests/b4b_parity.py /absolute/path/to/term-llm b4b
```

The suites use disposable installed profiles and loopback fixtures. The tool
journey exercises real QuickJS dispatch, a separately approved workspace
edit, and an approved custom script that receives exact JSON. The team
journey exercises simultaneous native worker traffic and a withheld random
token transferred through the actual shared board, not through the parent
prompt. Other journeys exercise explicit revocation, suspended team waits and
cancellation, skill and session scope, and a denied then approved file creation.
The paired script also accepts `go` or `b4a` with the corresponding comparator
executable. These tests do not validate behavior against a live provider.
