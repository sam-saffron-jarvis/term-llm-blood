#!/usr/bin/env python3
"""Prove real swarm request overlap using a gated loopback Responses server."""

import json
import sys
import threading
import unittest

from n06_swarm_fixture import SELECTOR, SwarmFixture


MEMBERS = ("alpha", "bravo", "charlie")
PROMPTS = {name: f"swarm fixture member {name}" for name in MEMBERS}
ANSWERS = {name: f"fixture answer for {name}" for name in MEMBERS}
ROSTER = "export default " + json.dumps({
    "agents": [{"agent": "developer", "prompt": PROMPTS[name]} for name in MEMBERS],
    "tools": [],
}) + ";\n"


class SwarmParallel(unittest.TestCase):
    def run_roster(self, concurrency):
        release = threading.Event()
        all_waiting = threading.Event()
        lock = threading.Lock()
        held = 0

        def reply(body, _index):
            nonlocal held
            with lock:
                held += 1
                if held == concurrency:
                    all_waiting.set()
            try:
                if not release.wait(timeout=20):
                    return 500, "fixture release deadline expired"
                wire_input = json.dumps(body.get("input"))
                matches = [name for name in MEMBERS if PROMPTS[name] in wire_input]
                if len(matches) != 1:
                    return 400, "expected exactly one roster prompt"
                return ANSWERS[matches[0]]
            finally:
                with lock:
                    held -= 1

        with SwarmFixture(BINARY, reply) as fx:
            roster = fx.cwd / "parallel.js"
            roster.write_text(ROSTER, encoding="utf-8")
            with fx.popen(
                "--config", str(fx.config), "swarm", roster.name,
                "--provider", SELECTOR, "--json", f"--concurrency={concurrency}",
            ) as proc:
                try:
                    reached_gate = all_waiting.wait(timeout=12)
                    with lock:
                        held_before_release = held
                    release.set()
                    stdout, stderr = proc.communicate(timeout=12)
                finally:
                    release.set()
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate(timeout=5)

            self.assertTrue(reached_gate, (concurrency, held_before_release, stderr))
            self.assertEqual(held_before_release, concurrency)
            self.assertEqual(proc.returncode, 0, (stdout, stderr))
            self.assertEqual(fx.gets, 1, "discovery must be shared by all members")
            self.assertEqual(fx.posts, len(MEMBERS), "one real request per member")
            self.assertEqual(fx.peak, concurrency, "unexpected peak live HTTP handlers")

        self.assertTrue(stdout.endswith(b"\n"), stdout)
        rows = [json.loads(line) for line in stdout.splitlines()]
        self.assertEqual(len(rows), len(MEMBERS), rows)
        rows.sort(key=lambda row: row["id"])
        for index, (row, name) in enumerate(zip(rows, MEMBERS), 1):
            self.assertEqual(row["id"], f"w{index:02d}")
            self.assertEqual(row["agent"], "developer")
            self.assertEqual(row["provider"], "chatgpt")
            self.assertEqual(row["model"], SELECTOR.split(":", 1)[1])
            self.assertEqual(row["output"], ANSWERS[name])
            self.assertFalse(row.get("error"), row)
        return rows

    def test_three_members_overlap_without_changing_receipts(self):
        serial = self.run_roster(concurrency=1)
        parallel = self.run_roster(concurrency=3)
        self.assertEqual(parallel, serial)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    BINARY = sys.argv[1]
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
