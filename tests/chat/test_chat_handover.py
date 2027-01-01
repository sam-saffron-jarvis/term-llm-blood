#!/usr/bin/env python3
"""Drive /handover preview and confirmation through the real terminal."""
from pathlib import Path
import sqlite3
import sys
import tempfile

from chat_session_fixture import OfflineChat


TARGET_SYSTEM = "Target agent only: carefully review the orchard."
BRIEFING = "Handover notes: check the orchard receipts."
INSTRUCTION = "Check the red orchard first."
START = "Explain the orchard plan."


def saved_ids(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        table = "sessions" if db.execute("SELECT 1 FROM sqlite_master WHERE name='sessions'").fetchone() else "blood_sessions"
        return [id for (id,) in db.execute(f"SELECT id FROM {table} ORDER BY number")]


def run(binary, root):
    with OfflineChat(binary, root, cols=105) as fixture:
        bundle = fixture.home / "config" / "term-llm" / "agents" / "orchard"
        bundle.mkdir(parents=True)
        (bundle / "agent.yaml").write_text("name: orchard\nagents_md: false\n", encoding="utf-8")
        (bundle / "system.md").write_text(TARGET_SYSTEM, encoding="utf-8")
        for reply in ("Original answer.", BRIEFING, BRIEFING, "Target continued from the briefing."):
            fixture.reply(reply)
        with fixture.launch("--no-search") as tty:
            tty.expect_idle()
            tty.send(START.encode() + b"\r")
            tty.expect("Original answer.")
            tty.expect_idle()
            ids = saved_ids(fixture.db)
            assert len(ids) == 1
            tty.send(b"/handover @orchard ollama:fixture:latest\r")
            tty.expect("Confirm handover")
            tty.expect(BRIEFING)
            briefing_req = fixture.wait_request(1)
            assert briefing_req["messages"][-1]["content"].endswith("Create the handover briefing now.")
            assert briefing_req["max_tokens"] == 12000
            assert all(m["content"] != TARGET_SYSTEM for m in briefing_req["messages"])
            # A clipped modal cannot confirm; neither resize, pasted Enter,
            # nor Escape may change sessions or submit to the recipient.
            tty.resize(12, 28)
            tty.expect("Handover")
            tty.send(b"\r")
            tty.expect("Enlarge the terminal")
            tty.resize(24, 105)
            tty.expect("Confirm handover")
            tty.send(b"\x1b[200~\r\x1b[201~")
            tty.send(b"\x1b")
            tty.expect("Handover cancelled.")
            assert saved_ids(fixture.db) == ids and len(fixture.requests) == 2
            tty.send(b"/ho orchard\r")
            tty.expect("Confirm handover")
            tty.send(b"\x1b[B\r")
            tty.expect("Instructions for @orchard")
            tty.send(INSTRUCTION.encode() + b"\r")
            tty.expect("Target continued from the briefing.")
            tty.expect_idle()
            request = fixture.wait_request(3)
            messages = request["messages"]
            assert TARGET_SYSTEM in messages[0]["content"], messages
            assert any("[Agent Handover: @default -> @orchard]" in m["content"] and INSTRUCTION in m["content"]
                       and BRIEFING in m["content"] for m in messages), messages
            assert messages[-1] == {"role": "user", "content": "Execute the pending tasks from the handover."}
            assert not any(m["content"] == START for m in messages), messages
            after = saved_ids(fixture.db)
            assert len(after) == 2 and after[0] == ids[0], after
            tty.send(b"/quit\r")
        assert len(fixture.requests) == 4


def light_and_script(binary, root):
    with OfflineChat(binary, root, cols=105) as fixture:
        agents = fixture.home / "config" / "term-llm" / "agents"
        for name, config in (("light-source", "handover_mode: light\n"), ("recipient", ""),
                             ("scripted", "handover_script: touch should-not-run\n")):
            bundle = agents / name
            bundle.mkdir(parents=True)
            (bundle / "agent.yaml").write_text(f"name: {name}\nagents_md: false\n{config}", encoding="utf-8")
            (bundle / "system.md").write_text("Light handover fixture only.", encoding="utf-8")
        fixture.reply("This exact reply is the light briefing.")
        with fixture.launch("--no-search", "@light-source") as tty:
            tty.expect_idle()
            tty.send(b"Please answer.\r")
            tty.expect("This exact reply is the light briefing.")
            tty.expect_idle()
            ids = saved_ids(fixture.db)
            # Extra Enter in the same terminal burst predates the review.
            tty.send(b"/handover @recipient\r\r")
            tty.expect("Confirm handover")
            tty.expect("This exact reply is the light briefing.")
            tty.send(b"\x1b")
            tty.expect("Handover cancelled.")
            tty.send(b"/handover @scripted\r")
            tty.expect("Native chat does not run handover scripts.")
            assert not (fixture.cwd / "should-not-run").exists()
            assert saved_ids(fixture.db) == ids and len(fixture.requests) == 1
            tty.send(b"/quit\r")


with tempfile.TemporaryDirectory(prefix="term-handover-") as root:
    root = Path(root).resolve()
    run(sys.argv[1], root / "compressed")
    light_and_script(sys.argv[1], root / "light")
print("OK: /handover previews, clipped/denied confirmation, light mode and confirmed target instructions")
