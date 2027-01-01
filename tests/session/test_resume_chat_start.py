#!/usr/bin/env python3
"""Chat resume startup: python3 -B tests/session/test_resume_chat_start.py ./term-llm.

Seeds two saved ask transcripts through the synthetic loopback proxy, then
starts the real chat executable in a PTY with a short resume selector and an
explicit initial prompt. Checks visible history and the ordered outbound
request, waits for the save, and reads the same session ID back from fresh
processes and from a restarted chat. Finally exercises bare -r/--resume so the
latest selection follows the store's ordered records (not the highest number),
never consumes the next prompt token, and keeps the current provider config.
"""

import json
from pathlib import Path
import re
import sys
import tempfile

from chat_driver import Chat
from chatgpt_driver import GPT


SESSION_ROW = re.compile(
    r"#([1-9][0-9]*)\s+([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"
)

SEED_USER_1 = "OrchardSeedQuestion"
SEED_REPLY_1 = "OrchardSeedAnswer"
REASON_CANARY = "ReasoningCanaryHidden"
OPAQUE_CANARY = "OpaqueCanaryHidden"
ASK_SYSTEM = "AskSystemCanaryHidden"
SEED_USER_2 = "HarborSecondQuestion"
SEED_REPLY_2 = "HarborSecondAnswer"
CHAT_SYSTEM = "ChatLaunchSystemMarker"
INITIAL_PROMPT = "InitialResumePrompt"
CHAT_REPLY_1 = "InitialResumeReply"
BARE_PROMPT = "BareLatestPrompt"
BARE_REPLY = "BareLatestReply"
CHAT_MODEL = "fixture"
SEEDED_MODEL = "gpt-6.2-sol-medium"


def hidden_reasoning_turn(reply, reasoning, opaque):
    """A synthetic Responses turn with hidden reasoning around visible text."""
    return [
        {"type": "response.output_item.added", "output_index": 1,
         "item": {"type": "reasoning", "id": "rs_fixture", "summary": []}},
        {"type": "response.reasoning_summary_text.delta", "output_index": 1,
         "summary_index": 0, "delta": reasoning},
        {"type": "response.output_text.delta", "output_index": 0, "delta": reply},
        {"type": "response.output_item.done", "output_index": 1,
         "item": {"type": "reasoning", "id": "rs_fixture",
                  "encrypted_content": opaque,
                  "summary": [{"type": "summary_text", "text": reasoning}]}},
        {"type": "response.completed", "response": {
            "id": "resp_fixture", "status": "completed",
            "usage": {"input_tokens": 2, "output_tokens": 3}}},
    ]


def sessions_run(fixture, db, *args):
    result = fixture.run("--session-db", db, "sessions", *args)
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert result.stderr == b"", (args, result.stderr)
    return result.stdout.decode("utf-8")


def show_detail(fixture, db, selector):
    text = sessions_run(fixture, db, "show", "--json", selector)
    return json.loads(text)


def list_rows(fixture, db):
    text = sessions_run(fixture, db, "list")
    rows = [(int(number), session_id)
            for number, session_id in SESSION_ROW.findall(text)]
    return text, rows


def unique_prefix(session_id, ids):
    """Shortest proper prefix that resolves to one session, never a number."""
    for length in range(1, len(session_id)):
        candidate = session_id[:length]
        if candidate.isdigit():
            continue
        if sum(other.startswith(candidate) for other in ids) == 1:
            return candidate
    raise AssertionError(f"no unique prefix for {session_id} among {ids}")


def assert_request(request, pairs, prompt, label):
    assert request.get("model") == CHAT_MODEL, (label, request)
    assert request.get("stream") is True, (label, request)
    expected = [{"role": "system", "content": CHAT_SYSTEM}]
    for user, assistant in pairs:
        expected.append({"role": "user", "content": user})
        expected.append({"role": "assistant", "content": assistant})
    expected.append({"role": "user", "content": prompt})
    assert request.get("messages") == expected, (label, request.get("messages"))
    wire = json.dumps(request, ensure_ascii=False)
    for forbidden in (REASON_CANARY, OPAQUE_CANARY, ASK_SYSTEM,
                      SEED_USER_2, SEED_REPLY_2, SEEDED_MODEL, "chatgpt"):
        assert forbidden not in wire, (label, forbidden, wire)


def assert_saved_detail(detail, pairs, original, label):
    meta = detail["session"]
    before = original["session"]
    assert meta["id"] == before["id"], (label, meta)
    assert meta["number"] == before["number"], (label, meta)
    assert meta["mode"] == before["mode"] == "ask", (label, meta)
    assert meta["provider"] == before["provider"] == "chatgpt", (label, meta)
    assert meta["created_at"] == before["created_at"], (label, meta)
    assert meta["updated_at"] >= before["updated_at"], (label, meta)
    assert meta["status"] == "complete", (label, meta)
    assert meta["user_turns"] == len(pairs), (label, meta)

    expected = []
    for turn_index, (prompt, reply) in enumerate(pairs, 1):
        expected.append((len(expected), turn_index, "user", prompt, []))
        expected.append((len(expected), turn_index, "assistant", reply, []))
    actual = [
        (m["sequence"], m["turn_index"], m["role"], m["text_content"], m["parts"])
        for m in detail["messages"]
    ]
    assert actual == expected, (label, actual)


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    sys.argv[1] = str(binary)
    with tempfile.TemporaryDirectory(prefix="chat-start-") as store_dir, \
            GPT() as fixture:
        db = Path(store_dir) / "sessions.db"
        fixture.turns = [
            hidden_reasoning_turn(SEED_REPLY_1, REASON_CANARY, OPAQUE_CANARY),
            SEED_REPLY_2,
        ]

        # Seed two real saved transcripts through ask and the fake proxy.
        first = fixture.run("ask", "--session-db", db, "-m", ASK_SYSTEM, SEED_USER_1)
        assert first.returncode == 0, first.stderr
        assert first.stdout == (SEED_REPLY_1 + "\n\n").encode("utf-8"), first.stdout
        assert first.stderr == b"", first.stderr
        second = fixture.run("ask", "--session-db", db, SEED_USER_2)
        assert second.returncode == 0, second.stderr
        assert second.stdout == (SEED_REPLY_2 + "\n\n").encode("utf-8"), second.stdout
        assert second.stderr == b"", second.stderr
        assert len(fixture.requests) == 2, len(fixture.requests)
        traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))

        text, rows = list_rows(fixture, db)
        assert len(rows) == 2 and {number for number, _ in rows} == {1, 2}, (text, rows)
        by_number = dict(rows)
        id1, id2 = by_number[1], by_number[2]
        # Seed #2 is newest by timestamp and by number tie-break.
        assert rows == [(2, id2), (1, id1)], (text, rows)

        before1 = show_detail(fixture, db, "#1")
        before2 = show_detail(fixture, db, "#2")
        assert before1["session"]["id"] == id1, before1["session"]
        assert before2["session"]["id"] == id2, before2["session"]
        assert before1["session"]["mode"] == "ask", before1["session"]
        assert before1["session"]["provider"] == "chatgpt", before1["session"]
        assert before1["session"]["model"] == SEEDED_MODEL, before1["session"]
        assert before1["session"]["user_turns"] == 1, before1["session"]
        assert [(m["role"], m["text_content"]) for m in before1["messages"]] == [
            ("user", SEED_USER_1), ("assistant", SEED_REPLY_1)], before1["messages"]
        for marker in (REASON_CANARY, OPAQUE_CANARY, ASK_SYSTEM):
            assert marker not in json.dumps(before1), marker
        assert (fixture.gets, len(fixture.headers), len(fixture.requests)) == traffic

        prefix = unique_prefix(id1, [id1, id2])
        assert id1.startswith(prefix) and prefix != id1 and len(prefix) < len(id1)
        assert sum(other.startswith(prefix) for other in (id1, id2)) == 1

        # Short resume with an explicit positional initial prompt in a PTY.
        with Chat(args=("--session-db", str(db), "-m", CHAT_SYSTEM,
                        "-r=" + prefix, INITIAL_PROMPT),
                  turns=[[CHAT_REPLY_1]], gap=0) as chat:
            chat.expect(SEED_USER_1)
            chat.expect(SEED_REPLY_1)
            chat.expect(INITIAL_PROMPT)
            chat.expect(CHAT_REPLY_1)
            chat.expect_idle()
            assert SEED_USER_2 not in chat.text and SEED_REPLY_2 not in chat.text, \
                chat.text[-900:]
            assert len(chat.requests) == 1, chat.requests
            assert_request(chat.requests[0], [(SEED_USER_1, SEED_REPLY_1)],
                           INITIAL_PROMPT, "short resume")
            assert chat.quit() == 0, chat.text[-900:]
            assert len(chat.requests) == 1, chat.requests

        # Wait-for-save readback on the same ID; the unrelated row is intact.
        after1 = show_detail(fixture, db, id1)
        assert_saved_detail(
            after1,
            [(SEED_USER_1, SEED_REPLY_1), (INITIAL_PROMPT, CHAT_REPLY_1)],
            before1, "short resume save")
        saved_wire = json.dumps(after1, ensure_ascii=False)
        for marker in (REASON_CANARY, OPAQUE_CANARY, ASK_SYSTEM, CHAT_SYSTEM):
            assert marker not in saved_wire, marker
        db_bytes = db.read_bytes()
        for marker in (REASON_CANARY, OPAQUE_CANARY, ASK_SYSTEM, CHAT_SYSTEM,
                       fixture.token):
            assert marker.encode("utf-8") not in db_bytes, marker
        assert show_detail(fixture, db, "#2") == before2, "unrelated session changed"
        text, rows = list_rows(fixture, db)
        assert rows == [(1, id1), (2, id2)], (text, rows)
        assert (fixture.gets, len(fixture.headers), len(fixture.requests)) == traffic

        # Restart readback by exact ID: both saved turns paint, no inference.
        with Chat(args=("--session-db", str(db), "-m", CHAT_SYSTEM,
                        "--resume=" + id1),
                  turns=[], gap=0) as chat:
            chat.expect(SEED_USER_1)
            chat.expect(SEED_REPLY_1)
            chat.expect(INITIAL_PROMPT)
            chat.expect(CHAT_REPLY_1)
            chat.expect_idle()
            assert SEED_USER_2 not in chat.text and SEED_REPLY_2 not in chat.text, \
                chat.text[-900:]
            assert len(chat.requests) == 0, chat.requests
            assert chat.quit() == 0, chat.text[-900:]
            assert len(chat.requests) == 0, chat.requests

        # Bare -r means latest from the ordered records and leaves the next
        # positional token as the initial prompt; provider config is unchanged.
        text, rows = list_rows(fixture, db)
        assert rows == [(1, id1), (2, id2)], (text, rows)
        assert rows[0][1] == id1
        with Chat(args=("--session-db", str(db), "-m", CHAT_SYSTEM,
                        "-r", BARE_PROMPT),
                  turns=[[BARE_REPLY]], gap=0) as chat:
            chat.expect(SEED_USER_1)
            chat.expect(SEED_REPLY_1)
            chat.expect(INITIAL_PROMPT)
            chat.expect(CHAT_REPLY_1)
            chat.expect(BARE_PROMPT)
            chat.expect(BARE_REPLY)
            chat.expect_idle()
            assert SEED_USER_2 not in chat.text and SEED_REPLY_2 not in chat.text, \
                chat.text[-900:]
            assert len(chat.requests) == 1, chat.requests
            assert_request(
                chat.requests[0],
                [(SEED_USER_1, SEED_REPLY_1), (INITIAL_PROMPT, CHAT_REPLY_1)],
                BARE_PROMPT, "bare -r latest")
            assert chat.quit() == 0, chat.text[-900:]
            assert len(chat.requests) == 1, chat.requests

        after3 = show_detail(fixture, db, id1)
        assert_saved_detail(
            after3,
            [(SEED_USER_1, SEED_REPLY_1), (INITIAL_PROMPT, CHAT_REPLY_1),
             (BARE_PROMPT, BARE_REPLY)],
            before1, "bare latest save")
        assert show_detail(fixture, db, "#2") == before2, "unrelated session changed"
        text, rows = list_rows(fixture, db)
        assert rows == [(1, id1), (2, id2)], (text, rows)

        # Bare --resume also selects the same recency-ordered latest record.
        with Chat(args=("--session-db", str(db), "-m", CHAT_SYSTEM, "--resume"),
                  turns=[], gap=0) as chat:
            chat.expect(SEED_USER_1)
            chat.expect(SEED_REPLY_1)
            chat.expect(INITIAL_PROMPT)
            chat.expect(CHAT_REPLY_1)
            chat.expect(BARE_REPLY)
            chat.expect_idle()
            assert SEED_USER_2 not in chat.text and SEED_REPLY_2 not in chat.text, \
                chat.text[-900:]
            assert len(chat.requests) == 0, chat.requests
            assert chat.quit() == 0, chat.text[-900:]
            assert len(chat.requests) == 0, chat.requests

        assert (fixture.gets, len(fixture.headers), len(fixture.requests)) == traffic

    print("OK: chat resume paints saved history, appends on the same ID, "
          "and bare latest follows ordered records")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
