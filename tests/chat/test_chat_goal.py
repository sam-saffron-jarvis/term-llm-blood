#!/usr/bin/env python3
"""Exercise /goal subcommands and metadata across a real chat restart."""
from pathlib import Path
import json
import sqlite3
import sys
import tempfile

from chat_session_fixture import OfflineChat


def run(binary, root):
    with OfflineChat(binary, root, cols=105) as fixture:
        with fixture.launch("--no-search") as tty:
            tty.expect_idle()
            tty.send(b"/goal\r")
            tty.expect("No goal set.")
            tty.send(b"/goal set\r")
            tty.expect("Usage: /goal set <objective> [--budget N]")
            tty.send(b"/goal set draft --tokens=0\r")
            tty.expect("--tokens requires a positive number")
            tty.send(b"/g produce  a report --token-budget=41\r")
            tty.expect("Goal set.")
            tty.send(b"/goal status\r")
            tty.expect("Goal: produce a report")
            tty.expect("Status: active")
            tty.expect("Budget: 0/41 tokens")
            tty.send(b"/goal pause\r")
            tty.expect("goal paused.")
            tty.send(b"/quit\r")
        assert fixture.requests == [], fixture.requests
        with sqlite3.connect(fixture.db.as_uri() + "?mode=ro", uri=True) as db:
            table = "sessions" if db.execute("SELECT 1 FROM sqlite_master WHERE name='sessions'").fetchone() else "blood_sessions"
            [(session_id,)] = db.execute(f"SELECT id FROM {table}").fetchall()
        with fixture.launch("--no-search", f"--resume={session_id}") as tty:
            tty.expect_idle()
            tty.send(b"/goal\r")
            tty.expect("Goal: produce a report")
            tty.expect("Status: paused")
            tty.send(b"/goal resume\r")
            tty.expect("goal resumed.")
            tty.send(b"/goal edit verify the report\r")
            tty.expect("Goal updated.")
            tty.send(b"/goal status\r")
            tty.expect("Goal: verify the report")
            tty.expect("Budget: 0/41 tokens")
            tty.send(b"/goal set another objective --budget 58\r")
            tty.expect("Goal set.")
            tty.send(b"/goal status\r")
            tty.expect("Budget: 0/58 tokens")
            tty.send(b"/quit\r")
        # Import the state an exhausted Go run would already have persisted.
        # An ordinary /goal resume must not reset those counters or activate it.
        with sqlite3.connect(fixture.db) as db:
            store = "sessions" if table == "sessions" else "blood_session_goals"
            [(wire,)] = db.execute(f"SELECT goal FROM {store}").fetchall()
            goal = json.loads(wire)
            goal.update(status="budget_limited", tokens_used=63)
            db.execute(f"UPDATE {store} SET goal=?", (json.dumps(goal),))
        with fixture.launch("--no-search", f"--resume={session_id}") as tty:
            tty.expect_idle()
            tty.send(b"/goal resume\r")
            tty.expect("Goal budget is exhausted")
            tty.send(b"/goal status\r")
            tty.expect("Status: budget_limited")
            tty.expect("Budget: 63/58 tokens")
            tty.send(b"/goal edit allow further work --budget=90\r")
            tty.expect("Goal updated.")
            tty.send(b"/goal status\r")
            tty.expect("Status: active")
            tty.expect("Budget: 63/90 tokens")
            tty.send(b"/goal clear\r")
            tty.expect("Goal cleared.")
            tty.send(b"/goal status\r")
            tty.expect("No goal set.")
            tty.send(b"/quit\r")
        assert fixture.requests == [], fixture.requests


def canonical(binary, root):
    with OfflineChat(binary, root, cols=105) as fixture:
        bundle = fixture.home / "config" / "term-llm" / "agents" / "goal-fixture"
        bundle.mkdir(parents=True)
        (bundle / "agent.yaml").write_text("name: goal-fixture\nagents_md: false\n", encoding="utf-8")
        (bundle / "system.md").write_text("Keep the goal fixture local.", encoding="utf-8")
        # A named chat uses the pinned Go session schema, even without a turn.
        with fixture.launch("--no-search", "@goal-fixture") as tty:
            tty.expect_idle()
            tty.send(b"/goal keep a canonical objective --budget=90\r")
            tty.expect("Goal set.")
            tty.send(b"/quit\r")
        with sqlite3.connect(fixture.db.as_uri() + "?mode=ro", uri=True) as db:
            [(session_id, wire)] = db.execute("SELECT id,goal FROM sessions").fetchall()
            goal = json.loads(wire)
            assert goal["status"] == "active" and goal["token_budget"] == 90, goal
        with fixture.launch("--no-search", f"--resume={session_id}") as tty:
            tty.expect_idle()
            tty.send(b"/goal status\r")
            tty.expect("Goal: keep a canonical objective")
            tty.expect("Budget: 0/90 tokens")
            tty.send(b"/quit\r")
        assert fixture.requests == []


with tempfile.TemporaryDirectory(prefix="term-goal-") as root:
    root = Path(root).resolve()
    run(sys.argv[1], root / "legacy")
    canonical(sys.argv[1], root / "canonical")
print("OK: /goal subcommands, budget syntax and zero-turn resume in both database formats")
