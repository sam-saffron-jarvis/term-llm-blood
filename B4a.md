# B4a: installed profiles in interactive chat

Start a fresh terminal chat with a trusted profile installed in the normal user
agent registry:

```text
term-llm chat @profile-name
/profile on
```

Type the command before the first user turn. Review the effective tools and
scope in the terminal, then press `y` to enable them for this conversation.
Enter or Esc declines. `/profile` (or `/profile status`) checks the current
state without enabling anything. `/profile off` revokes the grant. A new or
cleared conversation, a switch to saved history, a model change, or exit drops
it. Reopening history does not restore it. No provider request or tool runs
just because you open or accept the offer.

No new YAML is required. B4a is independent of the legacy T52 memory adapter and
B1–B3 startup choices; plain chat and existing opt-ins keep their defaults.
This is a grant for a **named installed user profile**, not for an arbitrary
`--agent` path, a profile from another search root, a built-in role, or a resumed
chat. Explicit CLI tool selections are not augmented. Existing profile and
preference denials, provider routes, and approval requirements remain in force.
A recognized Go profile is not necessarily eligible: unsupported active
requirements can make the grant unavailable rather than silently relaxing them.

## Capabilities

- **Local tools.** The grant can include the profile's permitted `read_file`,
  `glob`, `grep`, `edit_file`, `write_file` and `shell` tools. It does not make
  profile shell auto-run or named shell scripts into an approval bypass.
- **Delegation.** An explicit `spawn_agent` declaration can expose the existing
  worker tools without any memory tool. The supported route, effective profile
  restrictions and worker limits still apply; worker calls that require approval
  have their own terminal prompt. This does not grant Code Mode or its host
  bridge (`swarm.run` is not part of B4a).
- **Skills.** Eligible, selected installed skills can be activated with
  `activate_skill`. `read_skill_resource` can read a referenced `.md` or `.txt`
  file under `references/` in that activated skill. Approve each disclosure in
  the terminal. Neither action runs skill scripts, registers arbitrary new
  tools, nor widens ordinary file reads.
- **Custom JSON tools.** Existing `tools.custom` declarations can expose
  trusted, bundle-relative Python scripts using `call: json`. A call must match
  its supported input schema before the terminal asks for approval. Inspect
  the exact arguments, relative script path, and the displayed SHA-256 of the
  pinned sources. The hash covers the main script and its pinned sibling
  sources, not just the main file. Each call needs its own approval, even if
  the same call already ran. The script
  receives JSON on standard input, not arguments interpolated into a shell
  command. It runs with a restricted environment and bounded time and output
  (at most 60 seconds and 64 KiB of script output). Other Go calling
  conventions and arbitrary JSON Schema keywords are not supported.
- **Memory tools.** T52-recognized `memory_recall` and `memory_inspect`
  declarations keep their existing checks. B4a can also expose an eligible
  declared `memory_write` script; it is not an implicit capability or a
  host-side file edit. An update to a fragment requires the
  expected SHA-256 in the declared argument shape and its own exact approval.
  The script, not chat, is responsible for comparing that hash and reporting
  whether the write actually succeeded. An explicit `ok: false` result shows
  as failed in the terminal and Inspector without copying the raw receipt.
- **Session history.** `session_search` and `session_read` can be offered when
  the profile enables session history and startup supplies an eligible absolute
  `--session-db` path. A new store created by a named installed chat uses
  the Go-compatible schema; new chats in that schema record the trusted
  registry key, not the display name. No previous chats are relabeled, and
  private v1/v2 stores are not automatically converted or searchable.
  The tools read bounded excerpts of permitted chat history for that installed
  profile, not arbitrary DB paths, other profiles' sessions, or all stored
  records. The session grant does not approve a particular search or read.

A sanitized launch environment is **not a sandbox**: approved local scripts
and shell commands run with your account's OS permissions. Do not approve
untrusted code. Tool results, skill text, prompts, and history excerpts can
reach the selected provider; only approve material you intend to disclose.

## Verification

Run the control suite against an integrated executable:

```text
python3 -B tests/test_b4a_controls.py /absolute/path/to/term-llm
```

The suite uses real PTYs, synthetic installed profiles, a new fixture home and
session DB, and a local scripted endpoint. It checks no-grant behavior,
explicit tool restrictions, default decline, exact per-call approval, unsafe
scripts, invalid profiles, and cleanup after conversation switches.
