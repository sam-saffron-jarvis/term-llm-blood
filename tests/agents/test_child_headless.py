#!/usr/bin/env python3
"""Headless children can run, but a proposed cwd does not grant file access.

Exercise the native ask CLI without a PTY. The synthetic loopback provider
asks the child's advertised read_file to read a known file. The child must
return the workspace-confirmation denial and never disclose the fixture. A
separate, explicitly authorized control proves the fixture is readable.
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
CHILD_DONE = "Child remained within its permissions."
CHILD_READ_CALL = "headless-child-read-call"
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
    def test_spawn_without_tty_denies_child_read_and_keeps_call_ids(self) -> None:
        arguments = {
            "agent_name": PROFILE,
            "prompt": CHILD_PROMPT,
            "cwd": CWD,
            "wait": 5,
        }
        turns = [
            [tool(id=SPAWN_CALL, name="spawn_agent", arguments=json.dumps(arguments))],
            [tool(id=CHILD_READ_CALL, arguments=json.dumps({"path": "ledger.txt"}))],
            [CHILD_DONE],
            [FINAL],
        ]
        with Ask(
            args=("--porcelain", "--approval=prompt", "--tools", TOOLS),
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
                len(run.requests), 4, "the child must run but must not obtain a workspace grant"
            )
            initial, child, child_followup, followup = run.requests

            self.assertEqual(initial.get("model"), "fixture")
            self.assertEqual(tool_names(initial), ADVERTISED | {"manage_workspace"})
            self.assertEqual(
                initial.get("messages"), [{"role": "system", "content": "You are a helpful assistant."},
                                          {"role": "user", "content": QUESTION}]
            )
            self.assertEqual(followup.get("model"), initial.get("model"))
            self.assertEqual(tool_names(followup), tool_names(initial))
            self.assertIn("read_file", tool_names(child))
            self.assertIn(SYSTEM, child["messages"][0]["content"])
            self.assertIn(CHILD_PROMPT, child["messages"][-1]["content"])
            read_call, denied = scoped_replay(child, child_followup)
            self.assertEqual(read_call["id"], CHILD_READ_CALL)
            self.assertEqual(read_call["function"]["name"], "read_file")
            self.assertEqual(denied["tool_call_id"], CHILD_READ_CALL)
            self.assertIn("PERMISSION_DENIED", denied["content"])
            self.assertIn("interactive approval unavailable", denied["content"])

            call, result = scoped_replay(initial, followup)
            self.assertEqual(call.get("id"), SPAWN_CALL)
            self.assertEqual(call.get("type"), "function")
            self.assertEqual(call.get("function", {}).get("name"), "spawn_agent")
            self.assertEqual(json.loads(call["function"]["arguments"]), arguments)
            self.assertEqual(result.get("tool_call_id"), SPAWN_CALL)

            receipt = json.loads(result["content"])
            self.assertEqual(receipt["status"], "completed", receipt)
            self.assertEqual(receipt["output"].strip(), CHILD_DONE, receipt)
            self.assertTrue(receipt.get("agent_id"), receipt)

            for index, request in enumerate(run.requests):
                blob = json.dumps(request, ensure_ascii=False)
                self.assertNotIn(FIXTURE_CANARY, blob, index)
                self.assertNotIn(FIXTURE_TAIL, blob, index)
            self.assertNotIn(FIXTURE_CANARY.encode(), combined)
            self.assertNotIn(FIXTURE_TAIL.encode(), combined)

    def test_explicit_yolo_allows_read_in_control_run(self) -> None:
        arguments = {"path": FIXTURE}
        turns = [
            [tool(id=READ_CALL, name="read_file", arguments=json.dumps(arguments))],
            [CONTROL_FINAL],
        ]
        with Ask(
            args=("--porcelain", "--yolo", "--tools", TOOLS),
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
                initial.get("messages"), [{"role": "system", "content": "You are a helpful assistant."},
                                          {"role": "user", "content": QUESTION}]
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
