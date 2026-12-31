> **Unverified work in progress.** This branch is an incomplete source snapshot. It is not a release. Build and test the verified `main` branch instead.

# B5b — Recover interrupted work and branch native chat

Operational continuity is still an **explicit, per-conversation opt-in**. Ordinary `--session-db PATH` saves completed visible dialogue; it does not enable the recovery journal. No new configuration, upstream session schema, tool grant, or automatic retry is introduced.

## Enable and recover

1. Start eligible interactive native chat with an explicit private local session database, for example `term-llm chat --session-db ./history.db --agent PROFILE`. Use the normal provider configuration and a trusted installed profile (or an eligible unnamed chat). Start without an initial prompt or an explicit system/skill override.
2. Before the first turn, type `/continuity on` yourself, read the disclosure and press `y` to consent. Pasted input is not consent. `/continuity status` reports local status. This is separate from tool access and action approval. The private recovery checkpoint can exist before any completed reply.
3. After interruption, restart with the **same database and owner**, for example `term-llm chat --session-db ./history.db --resume=SELECTOR`. Bare `--resume` selects the most recently updated eligible session. Cold resume without an initial prompt does not send a request. If a route, owner, database identity, or durable revision no longer matches, do not treat the old companion as current or move it to another profile.
4. Read the recovered status and inspect the actual workspace before requesting a subsequent action. A completed action receipt means an outcome was observed; it does not mean the containing reply was completed or that an effect is still present. An `outcome_unknown` action may have done nothing, may have completed, or may have stopped partway through. An interrupted worker or queued steering record is not an active worker, and queued steering is not proof of delivery.

The next prompt can include retained tool pairs and a screened recovery note as **historical evidence**, never a new call or authorization. Missing replies, results, and prompts are not reconstructed by executing tools again. No live worker/team handle, script cell, raw script, approval, or credential is restored. Creating a new action uses the current configuration, allowlists, workspace, and existing tool approval flow.

## Navigate the conversation

| Control | What changes |
| --- | --- |
| `/undo` | Move back one completed user turn, including its reply and retained tool context. Requires continuity. |
| `/redo` | Restore the next undone turn and its retained context. Requires continuity. |
| `/fork` | Create a separate saved conversation through the current active turn. Without continuity this is transcript-only. The command takes no prompt and sends nothing. |
| `/tree` | Pick an earlier completed turn and branch there with Enter. The original remains available under its original session ID. |
| `/compact [GUIDANCE]` | Condense older working context locally without rewriting the visible saved transcript. Older details may be omitted. |

Undo/redo use a persisted position in continuous chats; they do not delete the original transcript. Sending a new prompt from an undone position starts a new branch, leaving the original path and its later turns available. The command does not put an undone prompt back into the composer. Undo does not cross the retained compaction boundary; redo does not re-run historical tools. Forking carries only eligible retained context through the chosen turn, not active tools or previous permissions. Operational branch controls require an idle boundary and can refuse while workers are active or have pending completion work.

**These commands change conversation context, not the workspace.** Undo cannot reverse edits, script effects, commands, or steering already delivered. Redo does not repeat them. Branch creation does not copy or reset workspace files. When chat reports stale state or an unconfirmed save, do not assume the last change was persisted; check the workspace and restart with the original database.

## Local data and limits

The companion sits beside the explicit database and is separate from the standard visible transcript. It is private, bounded, and tied to the database, session, owner, route, and revision. It can contain filtered dialogue, eligible completed `read_file`, `write_file`, `edit_file`, and bounded workspace `glob`/`grep` pairs, and screened action, worker/team relationship, and steering status. Eligible pairs retain matching call and result IDs; unsupported, unsafe or oversized material is omitted or screened, not regenerated. Filters cannot recognize every secret; do not enter secrets. The retained subset may be sent again to the selected provider when you send a new prompt.

For journaled actions, a durable pre-action marker is required before dispatch. A missing terminal marker means the outcome is unknown, not that the action failed or is safe to retry. Transcript and companion are separate commits: recovery checks the revision before deciding which completed context is usable. A stale, foreign, corrupt, or unconfirmed checkpoint is not permission to continue from guessed state. No recovery command reverses operating-system effects.

`/continuity off` disables capture and attempts to remove the current private continuity data, not the ordinary transcript. Treat a removal warning as unconfirmed. Neither turning continuity off nor using `/new` retracts earlier provider requests or reverses effects. `/new` and `/clear` start a separate conversation without carrying forward the previous opt-in.

## Verification scope

The command contract was compared against pinned Go source: one-turn LIFO undo/redo and a separate fork at the current tip. Blood intentionally does not refill the composer after undo or support auto-sending text from `/fork`. Source inspection alone does not verify persistence, provider payloads, or actual side effects. Those acceptance checks require integration and the disposable PTY and loopback-provider tests against the built standalone executable and the pinned Go comparator; no live providers are needed.
