#!/usr/bin/env python3
"""Headless ask cannot launch a read-capable child: python3 -B tests/test_n05_child_headless.py ./term-llm.

Runs the real native ask executable without a PTY against the synthetic
loopback provider. The literal --tools CSV and the trusted named child manifest
both allow read_file, and the spawn request names an existing proper descendant
of the workspace as cwd, so only the absent interactive approval blocks the
child. The parent must receive the interactive-approval denial under the
model's original call ID and no child request may reach the provider.

A second headless ask with the same flags proves the scoped fixture is
readable when no approval is required, so the denial cannot be explained by
missing tool selection, a bad profile manifest, or an unreadable fixture.

This exercises the non-PTY ask path only; the PTY approval journeys live in
test_n05_child_read.py and test_n05_child_denial.py.
"""

from __future__ import annotations

import json
import sys
import unittest

from ask_driver import Ask, tool


PROFILE = "headless-reader"
SYSTEM = "HEADLESS-READER-PROFILE-SYSTEM-4c1e"
QUESTION = "Summarize the synthetic ledger."
FINAL = "Headless denial final answer."
CHILD_SENTINEL = "CHILD-SPAWN-MUST-NOT-RUN"
CHILD_PROMPT = "Read the synthetic ledger and quote its first line."
CWD = "child/fixtures"
FIXTURE = f"{CWD}/ledger.txt"
FIXTURE_CANARY = "CHILD-FIXTURE-CANARY-9a3c"
FIXTURE_TAIL = "second synthetic fixture line"
SPAWN_CALL = "headless-spawn-call-1"
READ_CALL = "headless-read-call-2"
CONTROL_FINAL = "Headless read control final answer."
TOOLS = "spawn_agent,read_file"
ADVERTISED = {
    "spawn_agent",
    "read_file",
    "wait_agent",
    "continue_agent",
    "cancel_agent",
    "list_agents",
}

MANIFEST = (
    "name: Headless Reader Display Name\n"
    "description: Synthetic read-only child\n"
    "agents_md: false\n"
    "tools:\n"
    "  enabled: [read_file]\n"
)

FILES = {
    f".config/term-llm/agents/{PROFILE}/agent.yaml": MANIFEST,
    f".config/term-llm/agents/{PROFILE}/system.md": SYSTEM + "\n",
    FIXTURE: f"{FIXTURE_CANARY}\n{FIXTURE_TAIL}\n",
}


def tool_names(request: dict) -> set[str]:
    return {
        entry["function"]["name"]
        for entry in request.get("tools", [])
        if isinstance(entry, dict) and isinstance(entry.get("function"), dict)
    }


def scoped_replay(initial: dict, followup: dict) -> tuple[dict, dict]:
    """Return the single assistant call and matched tool result appended by the turn."""
    messages = followup.get("messages", [])
    assert len(messages) == len(initial.get("messages", [])) + 2, messages
    assert messages[:-2] == initial.get("messages"), messages
    assistant, result = messages[-2:]
    assert [assistant.get("role"), result.get("role")] == ["assistant", "tool"], messages
    calls = assistant.get("tool_calls") or []
    assert len(calls) == 1, calls
    return calls[0], result


class HeadlessChildApprovalTest(unittest.TestCase):
    def test_spawn_without_tty_denies_and_keeps_call_id_without_child_request(self) -> None:
        arguments = {
            "agent_name": PROFILE,
            "prompt": CHILD_PROMPT,
            "cwd": CWD,
            "wait": 5,
        }
        turns = [
            [tool(id=SPAWN_CALL, name="spawn_agent", arguments=json.dumps(arguments))],
            [FINAL],
            # Answers any rogue child request so the bug is recorded as an
            # extra provider request instead of a transport error.
            [CHILD_SENTINEL],
        ]
        with Ask(
            args=("--tools", TOOLS),
            turns=turns,
            question=QUESTION,
            files=FILES,
            start=0.05,
            gap=0.02,
        ) as run:
            code = run.finish(timeout=12)
            self.assertEqual(code, 0, (code, run.stdout, run.stderr))
            self.assertEqual(run.stdout.decode().strip(), FINAL, run.stdout)
            self.assertEqual(run.stderr, b"", run.stderr)
            combined = run.stdout + run.stderr
            for prompt in (b"Allow ", b"y/n"):
                self.assertNotIn(prompt, combined, "headless ask rendered an approval prompt")

            self.assertEqual(
                len(run.requests), 2, "headless denial must not launch a child request"
            )
            initial, followup = run.requests

            self.assertEqual(initial.get("model"), "fixture")
            self.assertEqual(tool_names(initial), ADVERTISED)
            self.assertEqual(
                initial.get("messages"), [{"role": "user", "content": QUESTION}]
            )
            self.assertEqual(followup.get("model"), initial.get("model"))
            self.assertEqual(tool_names(followup), ADVERTISED)

            call, result = scoped_replay(initial, followup)
            self.assertEqual(call.get("id"), SPAWN_CALL)
            self.assertEqual(call.get("type"), "function")
            self.assertEqual(call.get("function", {}).get("name"), "spawn_agent")
            self.assertEqual(json.loads(call["function"]["arguments"]), arguments)
            self.assertEqual(result.get("tool_call_id"), SPAWN_CALL)

            content = result.get("content")
            self.assertIsInstance(content, str)
            lowered = content.lower()
            self.assertIn("denied", lowered, content)
            self.assertIn("interactive approval required", lowered, content)
            self.assertNotIn("agent_id", content)
            self.assertNotIn("run_id", content)

            for index, request in enumerate(run.requests):
                blob = json.dumps(request, ensure_ascii=False)
                self.assertNotIn(FIXTURE_CANARY, blob, index)
                self.assertNotIn(CHILD_SENTINEL, blob, index)

    def test_same_flags_allow_scoped_read_when_no_approval_is_needed(self) -> None:
        arguments = {"path": FIXTURE}
        turns = [
            [tool(id=READ_CALL, name="read_file", arguments=json.dumps(arguments))],
            [CONTROL_FINAL],
        ]
        with Ask(
            args=("--tools", TOOLS),
            turns=turns,
            question=QUESTION,
            files=FILES,
            start=0.05,
            gap=0.02,
        ) as run:
            code = run.finish(timeout=12)
            self.assertEqual(code, 0, (code, run.stdout, run.stderr))
            self.assertEqual(run.stdout.decode().strip(), CONTROL_FINAL, run.stdout)
            self.assertEqual(run.stderr, b"", run.stderr)
            self.assertEqual(len(run.requests), 2, run.requests)
            initial, followup = run.requests
            self.assertEqual(tool_names(initial), ADVERTISED)
            self.assertEqual(
                initial.get("messages"), [{"role": "user", "content": QUESTION}]
            )

            call, result = scoped_replay(initial, followup)
            self.assertEqual(call.get("id"), READ_CALL)
            self.assertEqual(call.get("function", {}).get("name"), "read_file")
            self.assertEqual(json.loads(call["function"]["arguments"]), arguments)
            self.assertEqual(result.get("tool_call_id"), READ_CALL)
            content = result.get("content")
            self.assertIsInstance(content, str)
            self.assertIn(FIXTURE_CANARY, content)
            self.assertIn(FIXTURE_TAIL, content)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
