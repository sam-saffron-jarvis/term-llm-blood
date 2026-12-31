# B5b — Recover interrupted work and branch native chat

Operational continuity is still an **explicit, per-conversation opt-in**. Ordinary `--session-db PATH` saves completed visible dialogue; it does not enable the recovery journal. No new configuration, upstream session schema, tool grant, or automatic retry is introduced.

## Enable and recover

1. Start eligible interactive native chat with an explicit private local session database, for example `term-llm chat --session-db ./history.db --agent PROFILE`. Use the normal provider configuration and a trusted installed profile (or an eligible unnamed chat). Start without an initial prompt or an explicit system/skill override.
2. Before the first turn, type `/continuity on` yourself, read the disclosure and press `y` to consent. Pasted input is not consent. `/continuity status` reports local status. This is separate from tool access and action approval. Before the first provider request, chat reserves a real zero-exchange session and binds its private checkpoint. A failed reservation or initial checkpoint blocks that request. A bare reservation with no companion cannot enroll another conversation.
3. After interruption, restart with the **same database and owner**, for example `term-llm chat --session-db ./history.db --resume=SELECTOR`. Bare `--resume` selects the most recently updated eligible session. Use `--resume=#1` or the full ID to select a specific conversation. Cold resume without an initial prompt does not submit a chat turn. The interactive `/resume` browser cannot rebind an operational conversation. If a route, owner, database identity, or durable revision no longer matches, do not treat the old companion as current or move it to another profile.
4. Read the recovered status and inspect the actual workspace before requesting a subsequent action. A completed action receipt means an outcome was observed; it does not mean the containing reply was completed or that an effect is still present. An `outcome_unknown` action may have done nothing, may have completed, or may have stopped partway through. An interrupted worker or queued steering record is not an active worker, and queued steering is not proof of delivery.

The next prompt can include retained tool pairs and a screened recovery note as **historical evidence**, never a new call or authorization. Missing replies, results, and prompts are not reconstructed by executing tools again. No live worker/team handle, script cell, raw script, approval, or credential is restored. The saved owner key and installed profile root must still match; the instructions and allowed model come from current configuration. Do not pass a replacement agent, skills or system message, a conflicting route, or an automatic approval override. The active workspace is the one you launch in, not a saved path. To request eligible installed profile tools, type `/profile on` before the first new prompt and review the disclosure again. This is not approval for an individual edit or launch. If you have already sent a prompt without tools, restart to request this grant. Existing explicit CLI tool selections remain subject to their normal restrictions.

## Navigate the conversation

In an eligible storage-enabled chat, use `/help` or the Ctrl+P palette for the available commands. Global help describes saved-context navigation generally; the branch commands are not listed in chats with storage disabled.

| Control | What changes |
| --- | --- |
| `/undo` | Move back one completed user turn, including its reply and retained tool context. Requires continuity. |
| `/redo` | Restore the next undone turn and its retained context. Requires continuity. |
| `/fork` | Create a separate saved conversation through the current active turn. Without continuity this is transcript-only. The command takes no prompt and sends nothing. |
| `/tree` | Pick an earlier completed turn and branch there with Enter. The original remains available under its original session ID. |
| `/compact [GUIDANCE]` | Condense older working context locally without rewriting the visible saved transcript. Older details may be omitted. |

Undo/redo use a persisted position in continuous chats; they do not delete the original transcript. Sending a new prompt from an undone position starts a new branch, leaving the original path and its later turns available. The command does not put an undone prompt back into the composer. Undo does not cross the retained compaction boundary; redo does not re-run historical tools. Use `/fork` or redo to the tip before compacting an undone path. A `/tree` anchor older than the retained summary can use a filtered portion of the saved transcript but cannot recover discarded tool pairs. The original companion retains its cursor, so use `/redo` there to return to the full tip. Forking carries only eligible retained context through the chosen turn, not active tools or previous permissions. Operational branch controls require an idle boundary and can refuse while workers are active or have pending completion work.

**These commands change conversation context, not the workspace.** Undo cannot reverse edits, script effects, commands, or steering already delivered. Redo does not repeat them. Branch creation does not copy or reset workspace files. When chat reports stale state or an unconfirmed save, do not assume the last change was persisted; check the workspace and restart with the original database.

## Local data and limits

The companion is `<db>.b5a-<session-id>.json` beside the explicit database (mode `0600`). Keep the directory private. The local integrity stamp detects damage, not a malicious local account or rollback of both files. This is a Blood companion, not a Go schema change. Without it, only ordinary completed dialogue can be resumed. It is private, bounded, and tied to the database, session, owner, route, and revision. It can contain filtered dialogue, eligible completed `read_file`, `write_file`, `edit_file`, and bounded workspace `glob`/`grep` pairs, and screened action, worker/team relationship, and steering status. Eligible pairs retain matching call and result IDs; unsupported, unsafe or oversized material is omitted or screened, not regenerated. Filters cannot recognize every secret; do not enter secrets. The retained subset may be sent again to the selected provider when you send a new prompt.

A checkpoint has at most 32 retained exchanges and 64 KiB of encoded context. Dialogue fields are capped at 8 KiB and tool arguments at 1 KiB. A turn can retain up to eight whole rounds of eight calls within a 32 KiB staging budget. Read and search receipts are capped at 4 KiB; projected search output is limited to 64 rows and uses verified relative paths. Small eligible write and edit contents can be retained. Compaction is local, lossy and limited to older material; its summary is at most 4 KiB. An optional focus is limited to 512 bytes. Live advanced B3 exchanges keep their existing worker-specific request path; the compacted working context is used on ordinary continuity requests and cold resume.

An interrupted attempt keeps its **no saved final exchange** qualification even after another prompt succeeds in the same transcript position. Its dispatch receipts are not part of that later reply. If a mixed tool round cannot be retained, a later accepted round with the same tool name does not stand in for it. Each completed dispatch is represented by its own retained pair or its own screened ledger entry at save time. The previous checkpoint keeps the receipts until the matching transcript append; the successor omits only the specific completed dispatches covered by its pairs.

For journaled actions a durable marker precedes dispatch, even before the approval dialog. A missing terminal marker means the outcome is unknown, not that the action failed or is safe to retry. Direct writes and edits can include a screened relative target label. Script execution is tracked at the outer call, not as a transactional audit of every internal effect. B3 worker labels and generation numbers describe historical relationships only. Starts without observed terminal receipts are reported as interrupted on restart. A crash before the worker receipt can leave just the parent action marker. The action/worker ledger is bounded at 16 KiB. Settled calls covered by saved tool pairs need not stay in the ledger; when it cannot accommodate a new marker it blocks further dispatch rather than discard uncertain records.

The companion replaces a file atomically, with file and directory sync and a generation check. A prepared file can hold both the previous and proposed contexts, up to 256 KiB total. The broker checks the prepared generation under the database writer lock. If interrupted between commits, recovery checks the exact transcript prefix and selects the successor only when the staged append matches. Otherwise it uses the verified preceding state or rejects the mismatch. A crash can leave a private `.b5b-*.tmp` file; these are never loaded. A lost or damaged companion cannot establish the outcome of an earlier action.

`/continuity off` disables capture and attempts to remove the current private continuity data, not the ordinary transcript. After an unconfirmed removal, retry `/continuity off` or use `/new`; do not assume the local data is gone. Turning it off at an undone cursor keeps the original transcript and starts a separate session for later replies. Neither turning continuity off nor using `/new` retracts earlier provider requests or reverses effects. `/new` and `/clear` start a separate conversation without carrying forward the previous opt-in.

## Offline verification

On Linux x86-64, run the following from the standalone port with the two built executables. The fixtures use disposable homes, installed test profiles, local databases, real interactive terminals, and synthetic loopback providers only.

```sh
for test in tests/test_b5b_*.py; do
  python3 -B "$test" "$PWD/term-llm" || exit 1
done
python3 -B tests/b5b_parity.py "$PWD/term-llm" b5b
python3 -B tests/b5b_parity.py /absolute/path/to/pinned/go/term-llm go
```

The journeys check eligible help and palette, mixed and retained rounds with the same tool, a second cold restart after an unrelated successful reply, SIGKILL after a single actual approved edit on both a first and a later turn, loss of its terminal journal update, private worker/steering history, revocation, failed I/O, both sides of the transcript commit gap, a competing editor, exact tool pairs after compaction, and independent branches. The Go differential compares the next provider request after undo or redo and cold restart, not implementation details. In particular, Blood does not put an undone prompt in the composer, does not auto-send a prompt from `/fork`, and does not use Go's storage mechanism for the operational context.
