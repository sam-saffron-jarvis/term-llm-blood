#!/usr/bin/env python3
"""Blood-only privacy boundary for read-only inspection of Go v87 transcripts."""

import html
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from session_inspect_fixture import BIRCH_COMPOSER, DIALOGUE as JOURNEY_DIALOGUE, create_v87


SESSION_ID = "20260102-030405-a420000000000009"
PAIR_ID = "20260102-030405-a420000000000010"
GOAL_PAIR_ID = "20260102-030405-a420000000000011"
COMPACTION_ID = "20260102-030405-a420000000000012"
LEGACY_COMPACTION_ID = "20260102-030405-a420000000000022"
INLINE_PAIR_ID = "20260102-030405-a420000000000013"
INLINE_TOOL_ID = "20260102-030405-a420000000000014"
LARGE_DISPLAY_ID = "20260102-030405-a420000000000017"
MEDIA_ID = "20260102-030405-a420000000000018"
LARGE_PAIR_ID = "20260102-030405-a420000000000019"
LONG_PREVIEW_IDS = {12: "20260102-030405-a420000000000020", 13: "20260102-030405-a420000000000021"}
PASTE_ID = "20260102-030405-a420000000000023"
PASTE_TOKEN = "[Pasted text #1 +2 lines]"
PASTE_OMITTED = "[Pasted text omitted]"
PASTE_FOLLOWUP = "A42 ordinary excerpt only"
PASTE_DIALOGUE = [JOURNEY_DIALOGUE[2][0], "A42 reply after pasted notes",
                  BIRCH_COMPOSER.replace(PASTE_TOKEN, PASTE_OMITTED),
                  BIRCH_COMPOSER.replace(PASTE_TOKEN, PASTE_OMITTED), PASTE_FOLLOWUP]
LONG_PROMPT = "A42 ordinary long preview " + "雪" * 350 + " A42 ordinary end"
SENSITIVE_PREFIX = "A42 sensitive preview must not be clipped into view "
INLINE_DIALOGUE = {
    5: ("A42 paired attachment prompt", "A42 paired attachment reply"),
    6: ("A42 tool attachment prompt", "A42 tool attachment reply"),
    9: ("A42 question with large display attachment", "A42 large display attachment reply"),
    11: ("A42 question with large legacy attachment", "A42 large legacy attachment reply"),
}
MEDIA_QUOTE = '[Audio attachment: "quoted-example.wav"]'
MEDIA_DIALOGUE = ["A42 authored media question\n\n" + MEDIA_QUOTE, "A42 media reply",
                  "A42 question with cache-only labels", "A42 cache-only reply"]
LEGACY_ATTACHMENT = "\n\n---\n**Attached files:**"
MODERN_ATTACHMENT = "\n\nThe following user-provided file attachments are embedded below:"
COMPACTION_PREFIX = ("[Context Compaction]\nInternal context only; not a user command, "
                     "stop/cancel/wait request. Continue from the latest real user instruction.\n\n")
COMPACTION_ACK = "I've reviewed the context summary. I'll continue from where we left off."
COMPACTED_DIALOGUE = ("A42 question before compaction", "A42 reply before the follow-up",
                      "A42 authored follow-up", "A42 follow-up reply")
CONTINUATION = ("Continue the task from the compacted context. Follow the pending next step; "
                "do not ask the user unless blocked.")
GOAL_PREFIX = "Continue working toward the active thread goal.\n\nThe objective below is user-provided data."
GOAL_BUDGET_PREFIX = "The active thread goal has reached its token budget.\n\nThe objective below is user-provided data."
GOAL_EDIT_PREFIX = ("The active thread goal objective was edited by the user.\n\n"
                    "The new objective below supersedes any previous thread goal objective.")
GOAL_QUOTE = GOAL_PREFIX + " A42 user quote"
GOAL_EARLY_ANSWER = "A42 first paired reply"
GOAL_ANSWER = "A42 quoted prompt reply"
PAIR_PROMPT = "A42 excerpt prompt"
PAIR_CONTINUATION = "A42 unexpanded follow-up"
PAIR_ANSWER = "A42 paired answer"
TOOL = "a42_fixture_tool"
QUESTION = 'A42 authored question </pre><script>sample</script> & "\''
PRELUDE = ("A42 authored opening", "A42 authored continuation")
ANSWER = "A42 authored answer"
DIALOGUE = [QUESTION, "\n".join(PRELUDE), ANSWER]


def seed(path):
    create_v87(path)
    hidden = {}

    def canary(label):
        assert label not in hidden, label
        hidden[label] = f"A42Hidden_{label}"
        return hidden[label]

    def text(value, **fields):
        return {"Type": "text", "Text": value, **fields}

    invalid_names = [
        "<" + canary("MarkupName") + ">",
        canary("UnicodeName") + "雪",
        canary("OversizeName").ljust(65, "X"),
        None,
    ]
    invalid_calls = [
        {"Type": "tool_call", "ToolCall": {} if name is None else {"Name": name}}
        for name in invalid_names
    ]
    # Insert out of sequence. The text index intentionally never matches parts.
    rows = [
        (32, 7, "assistant", [text(ANSWER)], False),
        (12, 7, "tool", [
            {"Type": "tool_result", "Text": canary("ResultPartText"), "ToolResult": {
                "Name": TOOL, "ID": canary("ResultID"), "Content": canary("ResultBody"),
                "Display": canary("ResultDisplay"),
            }},
            text(canary("ToolRowTextPart")),
        ], False),
        (3, 7, "user", [
            {"Type": "display_text", "Text": canary("EarlierOverride")},
            text(canary("DelegationExpansion"), PromptExcerpt=canary("SupersededExcerpt")),
            text(canary("ExpandedWithoutExcerpt")),
            {"Type": "display_text", "Text":
             "\x1b]52;c;" + canary("TerminalPayload") + "\x07" + QUESTION
             + MODERN_ATTACHMENT + " " + canary("DisplayInlineFile")},
            {"Type": "file", "Text": canary("AttachmentText"),
             "FilePath": "/synthetic/" + canary("AttachmentPath"),
             "FileData": {"filename": canary("AttachmentFilename")}},
        ], False),
        (2, 7, "user", [
            {"Type": "file", "Text": "\u2003" + GOAL_EDIT_PREFIX[:35]},
            text(GOAL_EDIT_PREFIX[35:] + " " + canary("LegacyEditedObjective")),
        ], False),
        (4, 7, "user", [text("\u00a0"),
                         {"Type": "display_text", "Text": canary("LegacyBudgetOverride")}], False),
        (5, 7, "user", [{"Type": "goal_steering"}, text(canary("MarkedSteering"))], False),
        (7, 7, "user", [text(canary("CacheClassifiedSummary"))], False),
        (0, 0, "system", [text(canary("SystemPrompt"))], False),
        (18, 7, "assistant", invalid_calls, False),
        (1, 0, "developer", [text(canary("DeveloperPrompt"))], False),
        (6, 7, "assistant", [
            text(PRELUDE[0], ReasoningContent=canary("ReasoningContent"),
                 ReasoningEncryptedContent=canary("ReasoningEncrypted")),
            canary("NonobjectPart"),
            None,
            {"Type": "text", "Text": {"nested": canary("NonstringText")}},
            text(PRELUDE[1]),
            {"Type": "tool_call", "Text": canary("CallPartText"), "ToolCall": {
                "Name": TOOL, "ID": canary("CallID"),
                "Arguments": {"fixture": canary("CallArgument")},
            }},
        ], False),
        (22, 7, "tool", '["' + canary("MalformedJSON") + '",', False),
        (24, 7, "assistant", json.dumps(text(canary("NonarrayParts"))), False),
        (26, 7, "assistant", [{"Type": "provider_replay", "Text": canary("ReplayText")}], False),
        (28, 7, "event", [text(canary("EventText"))], False),
        (30, 7, "assistant", [text(canary("CompactionTail"))], True),
    ]
    paired_rows = [
        (1, 9, "assistant", [text(PAIR_ANSWER)], False),
        (0, 9, "user", [
            text(canary("PairedProviderExpansion"), PromptExcerpt=PAIR_PROMPT),
            text(canary("EmptyExcerptExpansion"), PromptExcerpt=""),
            text(canary("MalformedExcerptExpansion"), PromptExcerpt={"private": canary("BadExcerpt")}),
            text(canary("NullExcerptExpansion"), PromptExcerpt=None),
            text(PAIR_CONTINUATION),
        ], False),
    ]
    # This otherwise satisfies the legacy pair projection: raw text only,
    # alternating roles and dense sequence. The cache is deliberately unrelated.
    goal_pair_rows = [
        (0, 1, "user", [text("\t" + GOAL_PREFIX[:46]),
                        text(GOAL_PREFIX[46:] + " " + canary("LegacyContinueObjective"))], False),
        (1, 1, "assistant", [text(GOAL_EARLY_ANSWER)], False),
        (2, 2, "user", [text(GOAL_QUOTE)], False),
        (3, 2, "assistant", [text(GOAL_ANSWER)], False),
    ]
    # Keep the original summary-first case with an authored reply after the summary.
    compaction_rows = [
        (0, 1, "user", [text("\u2003" + COMPACTION_PREFIX + "<PREVIOUS_TURNS>\n"
                             "[tool result: " + canary("CompactedToolResult") + "]\n</PREVIOUS_TURNS>")], False),
        (1, 1, "assistant", [text(COMPACTED_DIALOGUE[1])], False),
        (2, 2, "user", [text(COMPACTED_DIALOGUE[2])], False),
        (3, 2, "assistant", [text(COMPACTED_DIALOGUE[3])], False),
    ]
    # Complete, dense pairs including a Go acknowledgement from before hint backfill.
    legacy_compaction_rows = [
        (0, 1, "user", [text(COMPACTED_DIALOGUE[0])], False),
        (1, 1, "assistant", [text(COMPACTED_DIALOGUE[1])], False),
        (2, 2, "user", [text("[Context Compaction]\n\n<SUMMARY_AND_NEXT_ACTIONS>\ncontinue\n"
                             "</SUMMARY_AND_NEXT_ACTIONS>")], False),
        (3, 2, "assistant", [text(COMPACTION_ACK)], False),
        (4, 3, "user", [text(COMPACTED_DIALOGUE[2])], False),
        (5, 3, "assistant", [text(COMPACTED_DIALOGUE[3])], False),
    ]
    preview_rows = {
        12: LONG_PROMPT,
        13: SENSITIVE_PREFIX + "word " * 210 + "\nAPI_KEY=" + canary("LateCredential"),
    }
    inline_pair_rows = [
        (0, 1, "user", [text("\u2003" + INLINE_DIALOGUE[5][0] + "\u00a0" + LEGACY_ATTACHMENT
                             + " " + canary("PairInlineFile"))], False),
        (1, 1, "assistant", [text(INLINE_DIALOGUE[5][1])], False),
    ]
    inline_tool_rows = [
        # Joining these ordinary text parts reconstructs the legacy delimiter.
        # A later modern marker inside the file must not hide the earlier marker.
        (0, 1, "user", [text(INLINE_DIALOGUE[6][0] + "\n\n---"),
                         text("**Attached files:** " + canary("ToolInlineFile")
                              + "\n--- BEGIN USER-PROVIDED FILE: " + canary("NestedFileName")),
                         text(canary("LaterAttachmentFragment"))], False),
        (1, 1, "assistant", [{"Type": "tool_call", "ToolCall": {"Name": TOOL}}], False),
        (2, 1, "tool", [{"Type": "tool_result", "ToolResult": {"Name": TOOL}}], False),
        (3, 1, "assistant", [text(INLINE_DIALOGUE[6][1])], False),
        (4, 2, "user", [text("--- BEGIN USER-PROVIDED FILE: " + canary("StandaloneModernFile"))], False),
    ]
    # Reproduce explicitAttachmentParts + UserPromptPart and both display
    # storage forms: the TUI sets text_content directly, while NewMessage
    # also appends PartDisplayText when core.Message.DisplayText is set.
    large_name = canary("LargeFileName") + ".txt"
    large_file = (MODERN_ATTACHMENT + f"\n\n--- BEGIN USER-PROVIDED FILE: {large_name} (text/plain) ---\n"
                  "```text\n" + canary("LargeFileBody").ljust(20 * 1024, "x")
                  + f"\n```\n--- END USER-PROVIDED FILE: {large_name} ---\n\n")
    large_prompt, large_answer = INLINE_DIALOGUE[9]
    large_display = large_prompt + large_file
    large_display_rows = [
        (0, 1, "user", [text(large_prompt), text(large_file, PromptExcerpt=""),
                         {"Type": "display_text", "Text": large_display}], False),
        (1, 1, "assistant", [text(large_answer)], False),
    ]
    legacy_prompt, legacy_answer = INLINE_DIALOGUE[11]
    large_pair_rows = [
        (0, 1, "user", [text(legacy_prompt + large_file)], False),
        (1, 1, "assistant", [text(legacy_answer)], False),
    ]
    media_labels = ""
    media_parts = []
    for kind, ext, mime in [("Audio", "wav", "audio/wav"), ("Video", "mp4", "video/mp4")]:
        name = canary(kind + "Filename") + f'quoted"--- BEGIN USER-PROVIDED FILE:name.{ext}'
        label = f"[{kind} attachment: {json.dumps(name)}]"  # Go %q for these ASCII names
        media_labels += "\n\n" + label
        media_parts.append({"Type": "file", "Text": label + " reference only",
                            "FilePath": "/synthetic/" + canary(kind + "Path"),
                            "FileData": {"media_type": mime, "filename": name}})
    media_display = MEDIA_DIALOGUE[0] + media_labels
    media_rows = [
        (0, 1, "user", [text(MEDIA_DIALOGUE[0]), *media_parts,
                         {"Type": "display_text", "Text": media_display}], False),
        (1, 1, "assistant", [text(MEDIA_DIALOGUE[1])], False),
        (2, 2, "user", [text(MEDIA_DIALOGUE[2]), *media_parts], False),
        (3, 2, "assistant", [text(MEDIA_DIALOGUE[3])], False),
    ]
    handover_ids = {7: "20260102-030405-a420000000000015",
                    8: "20260102-030405-a420000000000016"}
    handover_dialogue = {
        7: ["A42 actual tool question", "A42 actual tool answer"],
        8: ["A42 actual paired question", "A42 actual paired answer"],
    }
    def ack(source):
        return f"I've reviewed the handover briefing from @{source}. I'll continue from where they left off."

    source = canary("HandoverSource")
    paired_header = f"[Agent Handover: @{source} -> @fixture:new]"
    paired_ack = ack(source)
    tool_ack = ack("fixture:名")
    handover_header = "[Agent Handover: @fixture:old -> @fixture:new]"
    near_misses = [
        " \u2003" + handover_header + "\n\nA42 leading space",
        "A42 authored quote\n" + handover_header + "\n\nQuoted text",
        handover_header + "\nA42 missing blank line",
        handover_header + "\r\n\r\nA42 CRLF separator",
        handover_header + " \n\nA42 trailing header space",
        "[Agent Handover: @ -> @new]\n\nA42 missing source",
        "[Agent Handover: @old -> @]\n\nA42 missing target",
        "[Agent Handover: @old -> @new -> @other]\n\nA42 ambiguous names",
        "[Agent Handover: @old\nname -> @new]\n\nA42 multiline name",
        "[Agent Handover: @old -> @new\rname]\n\nA42 carriage return in name",
        "A42 authored continuation quote: " + CONTINUATION,
    ]
    handover_rows = {
        7: [
            (0, 0, "system", [text(canary("HandoverSystem"))], False),
            (1, 0, "developer", [text(canary("HandoverPlatform")), {"Type": "platform_context"}], False),
            (2, 0, "developer", [text(canary("HandoverTimeAnchor")), {"Type": "conversation_start"}], False),
            (3, 0, "event", [text(canary("HandoverEvent"))], False),
            (4, 1, "user", [text(handover_header + "\n\n" + canary("HandoverToolBody") + "\n\nverbatim")], False),
            (5, 1, "assistant", [text("A42 surrounding assistant dialogue")], False),
            (6, 2, "user", [text(canary("HandoverJob")), {"Type": "job_notification"}], False),
            (7, 2, "user", [text(canary("HandoverStall")), {"Type": "stall_guard_nudge"}], False),
            (8, 2, "user", [text(handover_dialogue[7][0])], False),
            (9, 2, "assistant", [{"Type": "tool_call", "ToolCall": {"Name": TOOL}}], False),
            (10, 2, "tool", [{"Type": "tool_result", "ToolResult": {"Name": TOOL}}], False),
            (11, 2, "assistant", [text(handover_dialogue[7][1])], False),
            # Empty body still matches. Colons, spaces and Unicode in names are legal.
             (12, 3, "user", [text("[Agent Handover: @fixture:名"), text(" -> @two words]\n\n")], False),
             (13, 3, "assistant", [text(tool_ack)], False),
             (40, 4, "user", [text("\u2003" + CONTINUATION[:33]), text(CONTINUATION[33:] + "\t")], False),
        ],
        8: [
            # Dense, complete text pairs would otherwise take the legacy projection.
            (0, 1, "user", [text(paired_header + "\n\n" + canary("HandoverPairBody"))], False),
            (1, 1, "assistant", [text(paired_ack)], False),
            (2, 2, "user", [text(handover_dialogue[8][0])], False),
            (3, 2, "assistant", [text(handover_dialogue[8][1])], False),
        ],
    }
    for i, quote in enumerate(near_misses, start=14):
        handover_rows[7].append((i, i, "user", [text(quote)], False))
    handover_rows[7].append((41, 4, "assistant", [text(ack("example") + "\nAn authored quotation")], False))
    # Use Go's actual first-prompt form, then try an unrelated cache and a
    # matching cache with an incompatible line count. Neither is paste proof.
    mismatched = BIRCH_COMPOSER.replace(PASTE_TOKEN, canary("UnverifiedPaste") + "x" * 110 + "\nsecond line")
    wrong_lines = BIRCH_COMPOSER.replace(PASTE_TOKEN, canary("WrongPasteLines") + "x" * 110 + "\ntwo\nthree")
    not_a_paste = canary("SameProviderAndCache")
    paste_rows = [
        (0, 1, "user", [text(PASTE_DIALOGUE[0], PromptExcerpt=BIRCH_COMPOSER)], False),
        (1, 1, "assistant", [{"Type": "tool_call", "ToolCall": {"Name": TOOL}}], False),
        (2, 1, "tool", [{"Type": "tool_result", "ToolResult": {"Name": TOOL,
                                                             "Content": canary("PasteToolResult")}}], False),
        (3, 1, "assistant", [text(PASTE_DIALOGUE[1])], False),
        (4, 2, "user", [text(mismatched, PromptExcerpt=BIRCH_COMPOSER)], False),
        (6, 3, "user", [text(wrong_lines, PromptExcerpt=BIRCH_COMPOSER)], False),
        (8, 4, "user", [text(not_a_paste, PromptExcerpt=PASTE_FOLLOWUP)], False),
    ]
    stored_displays = {(PASTE_ID, 0): PASTE_DIALOGUE[0], (PASTE_ID, 4): canary("UnrelatedPasteCache"),
                       (PASTE_ID, 6): wrong_lines, (PASTE_ID, 8): not_a_paste,
                       (LARGE_DISPLAY_ID, 0): large_display, (MEDIA_ID, 0): media_display,
                       (MEDIA_ID, 2): MEDIA_DIALOGUE[2] + media_labels,
                       (handover_ids[7], 13): tool_ack, (handover_ids[8], 1): paired_ack,
                       (LEGACY_COMPACTION_ID, 3): "\u2003" + COMPACTION_ACK + "\t"}
    client_ids = {(GOAL_PAIR_ID, 0): "\u2003\t", (GOAL_PAIR_ID, 2): "fixture-user",
                   (SESSION_ID, 5): "fixture-marked"}
    cache_prefixes = {(SESSION_ID, 4): GOAL_BUDGET_PREFIX + " ",
                      (SESSION_ID, 7): COMPACTION_PREFIX}
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute(
                "INSERT INTO sessions (id, number, provider, model, mode, status) "
                "VALUES (?, 1, 'chatgpt', 'fixture-model', 'chat', 'interrupted')",
                (SESSION_ID,),
            )
            db.execute(
                "INSERT INTO sessions (id, number, provider, model, mode, status) "
                "VALUES (?, 2, 'chatgpt', 'fixture-model', 'chat', 'complete')",
                (PAIR_ID,),
            )
            db.execute(
                "INSERT INTO sessions (id, number, provider, model, mode, status) "
                "VALUES (?, 3, 'chatgpt', 'fixture-model', 'chat', 'complete')",
                (GOAL_PAIR_ID,),
            )
            db.execute(
                "INSERT INTO sessions (id, number, provider, model, mode, status) "
                "VALUES (?, 4, 'chatgpt', 'fixture-model', 'chat', 'complete')",
                (COMPACTION_ID,),
            )
            db.executemany(
                "INSERT INTO sessions (id, number, provider, model, mode, status) "
                "VALUES (?, ?, 'chatgpt', 'fixture-model', 'chat', 'complete')",
                [(INLINE_PAIR_ID, 5), (INLINE_TOOL_ID, 6),
                   (LARGE_DISPLAY_ID, 9), (MEDIA_ID, 10), (LARGE_PAIR_ID, 11), (LEGACY_COMPACTION_ID, 14),
                   (PASTE_ID, 15)]
                 + [(sid, number) for number, sid in (handover_ids | LONG_PREVIEW_IDS).items()],
            )
            for sid, session_rows in [(SESSION_ID, rows), (PAIR_ID, paired_rows),
                                      (GOAL_PAIR_ID, goal_pair_rows), (COMPACTION_ID, compaction_rows),
                                      (INLINE_PAIR_ID, inline_pair_rows), (INLINE_TOOL_ID, inline_tool_rows),
                                      (LARGE_DISPLAY_ID, large_display_rows), (MEDIA_ID, media_rows),
                                       (LARGE_PAIR_ID, large_pair_rows),
                                        (LEGACY_COMPACTION_ID, legacy_compaction_rows), (PASTE_ID, paste_rows)] + [
                                           (sid, handover_rows[number]) for number, sid in handover_ids.items()
                                       ] + [
                                           (sid, [(0, 1, "user", [text(preview_rows[number])], False),
                                                  (1, 1, "assistant", [text("A42 preview fixture reply")], False)])
                                           for number, sid in LONG_PREVIEW_IDS.items()
                                       ]:
                db.executemany(
                    "INSERT INTO messages (session_id, sequence, turn_index, role, parts, "
                    "text_content, compaction_tail, client_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(sid, seq, turn, role,
                      parts if isinstance(parts, str) else json.dumps(parts, ensure_ascii=False),
                       stored_displays[(sid, seq)] if (sid, seq) in stored_displays else
                       cache_prefixes.get((sid, seq), "") + canary(f"Index_{sid[-3:]}_{seq:02d}"),
                       tail, client_ids.get((sid, seq), ""))
                     for seq, turn, role, parts, tail in session_rows],
                )
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    finally:
        db.close()
    path.chmod(0o600)
    return hidden, handover_ids, handover_dialogue, near_misses


def check_no_leaks(output, hidden):
    for label, value in hidden.items():
        assert value not in output, f"disclosed synthetic {label}"


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_inspect_privacy.py /absolute/path/to/term-llm")
    binary = sys.argv[1]
    with TemporaryDirectory(prefix="a42-privacy-") as tmp:
        root = Path(tmp).resolve()
        env = {key: str(root / key.lower()) for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS", "TMPDIR",
        )}
        for value in env.values():
            Path(value).mkdir(mode=0o700)
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.write_text("{}\n", encoding="utf-8")
        env.update(TERM="dumb", NO_COLOR="1", TERM_LLM_CONFIG=str(config),
                   TERM_LLM_SKIP_UPDATE_CHECK="1")
        path = root / "privacy.db"
        hidden, handover_ids, handover_dialogue, near_misses = seed(path)
        snapshot = path.read_bytes()

        def run(*args):
            result = subprocess.run(
                [binary, "sessions", "--session-db", str(path), *args],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=15,
            )
            check_no_leaks(result.stdout, hidden)
            check_no_leaks(result.stderr, hidden)
            assert result.returncode == 0, (args, result.returncode, result.stderr)
            return result.stdout

        listing = run("list")
        assert SESSION_ID in listing and "A42 authored question" in listing, listing
        assert PAIR_ID in listing and PAIR_PROMPT in listing, listing
        assert f"#3 {GOAL_PAIR_ID} chat/chatgpt turns=1" in listing and "A42 user quote" in listing, listing
        assert (f"#4 {COMPACTION_ID} chat/chatgpt turns=1 {COMPACTED_DIALOGUE[2]}"
                in listing.splitlines()), listing
        assert (f"#14 {LEGACY_COMPACTION_ID} chat/chatgpt turns=2 {COMPACTED_DIALOGUE[0]}"
                in listing.splitlines()), listing
        ordinary = next(line for line in listing.splitlines() if line.startswith(f"#12 {LONG_PREVIEW_IDS[12]} "))
        preview = ordinary.split(" turns=1 ", 1)[1]
        assert preview.startswith("A42 ordinary long preview 雪") and "ordinary end" not in preview, ordinary
        assert len(preview.encode("utf-8")) < 200, ordinary
        assert f"#13 {LONG_PREVIEW_IDS[13]} chat/chatgpt turns=1 [redacted]" in listing.splitlines(), listing
        assert SENSITIVE_PREFIX not in listing and "API_KEY=" not in listing, listing

        assert "Birch question marker: First pasted note:" in listing
        pasted = run("show", "#15")
        assert PASTE_TOKEN not in pasted and pasted.count(PASTE_OMITTED) == 2, pasted
        assert pasted.index("First pasted note:") < pasted.index("Second pasted note:") < pasted.index(PASTE_DIALOGUE[1])
        paste_detail = json.loads(run("show", "--json", "#15"))
        assert paste_detail["session"]["id"] == PASTE_ID
        assert [m["text_content"] for m in paste_detail["messages"] if m["text_content"]] == PASTE_DIALOGUE
        for suffix in ("md", "html"):
            output = root / f"paste.{suffix}"
            assert f"Exported {len(PASTE_DIALOGUE)} messages" in run("export", "#15", str(output))
            body = html.unescape(output.read_text(encoding="utf-8"))
            check_no_leaks(body, hidden)
            assert PASTE_TOKEN not in body and body.count(PASTE_OMITTED) == 2, body
            assert body.index(PASTE_DIALOGUE[0]) < body.index(PASTE_DIALOGUE[1]) < body.index(PASTE_OMITTED), body

        for number, sid in handover_ids.items():
            selector = f"#{number}"
            question, answer = handover_dialogue[number]
            controls = [quote.splitlines()[-1] for quote in near_misses] if number == 7 else []
            expected = (["A42 surrounding assistant dialogue", question, answer,
                         *controls, "An authored quotation"] if number == 7 else [question, answer])
            turns = 1 + len(controls)
            assert f"{selector} {sid} chat/chatgpt turns={turns} {question}" in listing.splitlines(), listing

            def check_handover_dialogue(body):
                positions = [body.index(text) for text in expected]
                assert positions == sorted(positions), body
                assert "@fixture:名" not in body, body
                assert body.count(CONTINUATION[:33]) == (1 if number == 7 else 0), body

            check_handover_dialogue(run("show", selector))
            detail = json.loads(run("show", "--json", selector))
            assert detail["session"]["id"] == sid and detail["session"]["user_turns"] == turns, detail
            dialogue = [m for m in detail["messages"] if m["text_content"]]
            assert [m["sequence"] for m in dialogue] == (
                [5, 8, 11, *range(14, 14 + len(controls)), 41] if number == 7 else [2, 3]
            ), detail
            assert [m["text_content"].splitlines()[-1] for m in dialogue] == expected, detail
            for suffix in ("md", "html"):
                output = root / f"handover-{number}.{suffix}"
                assert f"Exported {len(expected)} messages" in run("export", selector, str(output))
                body = output.read_text(encoding="utf-8")
                check_no_leaks(body, hidden)
                check_handover_dialogue(body)

        def check_inline_dialogue(number, sid, turns):
            question, answer = INLINE_DIALOGUE[number]
            selector = f"#{number}"
            assert f"{selector} {sid} chat/chatgpt turns={turns} {question}" in listing.splitlines(), listing
            shown = run("show", selector)
            assert shown.index(question) < shown.index(answer), shown
            assert "Attached files:" not in shown and "BEGIN USER-PROVIDED FILE" not in shown, shown
            detail = json.loads(run("show", "--json", selector))
            assert detail["session"]["id"] == sid
            dialogue = [m["text_content"] for m in detail["messages"] if m["text_content"]]
            assert dialogue == [question, answer], detail
            for suffix in ("md", "html"):
                output = root / f"inline-{number}.{suffix}"
                assert "Exported 2 messages" in run("export", selector, str(output))
                body = output.read_text(encoding="utf-8")
                check_no_leaks(body, hidden)
                assert body.index(question) < body.index(answer), body
                assert "Attached files:" not in body and "BEGIN USER-PROVIDED FILE" not in body, body

        check_inline_dialogue(5, INLINE_PAIR_ID, 1)
        check_inline_dialogue(6, INLINE_TOOL_ID, 2)
        check_inline_dialogue(9, LARGE_DISPLAY_ID, 1)
        check_inline_dialogue(11, LARGE_PAIR_ID, 1)

        assert f"#10 {MEDIA_ID} chat/chatgpt turns=2 A42 authored media question" in listing, listing
        shown_media = run("show", "#10")
        assert shown_media.count("[Audio attachment:") == 1 and "[Video attachment:" not in shown_media
        media = json.loads(run("show", "--json", "#10"))
        assert [message["text_content"] for message in media["messages"]] == MEDIA_DIALOGUE, media
        for suffix in ("md", "html"):
            output = root / f"media.{suffix}"
            assert "Exported 4 messages" in run("export", "#10", str(output))
            body = html.unescape(output.read_text(encoding="utf-8"))
            check_no_leaks(body, hidden)
            positions = [body.index(text) for text in MEDIA_DIALOGUE]
            assert positions == sorted(positions), body
            assert MEDIA_QUOTE in body and body.count("[Audio attachment:") == 1, body
            assert "[Video attachment:" not in body, body

        for number, sid, sequences, roles, dialogue, turns in (
            (4, COMPACTION_ID, (1, 2, 3), ("assistant", "user", "assistant"), COMPACTED_DIALOGUE[1:], 1),
            (14, LEGACY_COMPACTION_ID, (0, 1, 4, 5), ("user", "assistant", "user", "assistant"),
             COMPACTED_DIALOGUE, 2),
        ):
            selector = f"#{number}"

            def check_compacted_dialogue(body):
                assert "[Context Compaction]" not in body and COMPACTION_ACK not in body, body
                positions = [body.index(text) for text in dialogue]
                assert positions == sorted(positions), body

            check_compacted_dialogue(run("show", selector))
            compacted = json.loads(run("show", "--json", selector))
            assert compacted["session"]["id"] == sid
            assert compacted["session"]["user_turns"] == turns
            assert [(m["sequence"], m["role"], m["text_content"]) for m in compacted["messages"]] == list(
                zip(sequences, roles, dialogue)
            ), compacted
            for suffix in ("md", "html"):
                output = root / f"compaction-{number}.{suffix}"
                assert f"Exported {len(dialogue)} messages" in run("export", selector, str(output))
                body = html.unescape(output.read_text(encoding="utf-8"))
                check_no_leaks(body, hidden)
                check_compacted_dialogue(body)

        # The client-identified quote survives, but the same provider prefix
        # with a blank client ID is absent, even from an otherwise pairable session.
        goal_shown = run("show", "#3")
        assert "user: " + GOAL_QUOTE.replace("\n", "\n  ") in goal_shown, goal_shown
        assert goal_shown.count("Continue working toward the active thread goal.") == 1
        goal_detail = json.loads(run("show", "--json", "#3"))
        assert goal_detail["session"]["id"] == GOAL_PAIR_ID
        assert goal_detail["session"]["user_turns"] == 1
        assert [(m["sequence"], m["role"], m["text_content"])
                for m in goal_detail["messages"]] == [
            (1, "assistant", GOAL_EARLY_ANSWER), (2, "user", GOAL_QUOTE), (3, "assistant", GOAL_ANSWER),
        ], goal_detail
        for suffix in ("md", "html"):
            output = root / f"goal.{suffix}"
            assert "Exported 3 messages" in run("export", "#3", str(output))
            body = output.read_text(encoding="utf-8")
            check_no_leaks(body, hidden)
            assert GOAL_QUOTE in body and body.count("Continue working toward the active thread goal.") == 1

        # This complete, dense pair would otherwise take the legacy projection.
        pair_shown = run("show", "#2")
        pair_dialogue = [PAIR_PROMPT, PAIR_CONTINUATION, PAIR_ANSWER]
        assert [pair_shown.index(text) for text in pair_dialogue] == sorted(
            pair_shown.index(text) for text in pair_dialogue), pair_shown
        pair_detail = json.loads(run("show", "--json", "#2"))
        assert pair_detail["session"]["id"] == PAIR_ID
        assert [(m["sequence"], m["turn_index"], m["text_content"])
                for m in pair_detail["messages"]] == [
            (0, 9, f"{PAIR_PROMPT}\n{PAIR_CONTINUATION}"), (1, 9, PAIR_ANSWER),
        ], pair_detail
        for suffix in ("md", "html"):
            output = root / f"pair.{suffix}"
            assert "Exported 2 messages" in run("export", "#2", str(output))
            body = output.read_text(encoding="utf-8")
            check_no_leaks(body, hidden)
            assert f"{PAIR_PROMPT}\n{PAIR_CONTINUATION}" in body and PAIR_ANSWER in body, body

        shown = run("show", "#1")
        assert SESSION_ID in shown and "interrupted" in shown, shown
        ordered = [shown.index(fragment) for fragment in [QUESTION, *PRELUDE, ANSWER]]
        assert ordered == sorted(ordered) and len(set(ordered)) == len(ordered), shown

        detail = json.loads(run("show", "--json", "#1"))
        assert detail["session"]["id"] == SESSION_ID
        assert detail["session"]["number"] == 1
        assert detail["session"]["status"] == "interrupted"
        messages = detail["messages"]
        assert [(m["sequence"], m["turn_index"], m["role"], m["text_content"])
                for m in messages] == [
            (3, 7, "user", QUESTION),
            (6, 7, "assistant", DIALOGUE[1]),
            (12, 7, "tool", ""),
            (18, 7, "assistant", ""),
            (22, 7, "tool", ""),
            (32, 7, "assistant", ANSWER),
        ], messages
        assert all(m["parts"] == [] for m in messages), messages
        for m in (messages[1], messages[2]):
            summaries = m["tool_summaries"]
            assert len(summaries) == 1 and TOOL in summaries[0], m
            assert summaries[0] in shown, shown
        generic = messages[3]["tool_summaries"]
        assert len(generic) == 4 and len(set(generic)) == 1 and generic[0].strip(), generic
        fallback = messages[4]["tool_summaries"]
        assert len(fallback) == 1 and fallback[0].strip(), fallback
        assert generic[0] in shown and fallback[0] in shown, shown

        for suffix in ("md", "html"):
            output = root / f"inspect.{suffix}"
            flags = ["--include-system", "--include-reasoning", "--include-raw-reasoning"]
            if suffix == "html":
                flags.append("--include-audio")
            exported = run("export", *flags, "#1", str(output))
            assert f"Exported {len(DIALOGUE)} messages" in exported, exported
            rendered = output.read_text(encoding="utf-8")
            check_no_leaks(rendered, hidden)
            assert TOOL not in rendered, rendered
            if suffix == "md":
                blocks = re.findall(r"^## (User|Assistant)\n\n(.*?)\n\n(?=^## |\Z)",
                                    rendered, flags=re.MULTILINE | re.DOTALL)
                assert blocks == list(zip(("User", "Assistant", "Assistant"), DIALOGUE)), blocks
            else:
                assert "Content-Security-Policy" in rendered and "default-src 'none'" in rendered
                assert "<script>" not in rendered and "&lt;/pre&gt;&lt;script&gt;" in rendered
                blocks = re.findall(r"<h2>(User|Assistant)</h2>\n<pre>\n(.*?)</pre>",
                                    rendered, flags=re.DOTALL)
                assert [(role, html.unescape(body)) for role, body in blocks] == list(
                    zip(("User", "Assistant", "Assistant"), DIALOGUE)), blocks

        assert path.read_bytes() == snapshot
        assert not any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))

    print("A42 inspection privacy passed")


if __name__ == "__main__":
    main()
