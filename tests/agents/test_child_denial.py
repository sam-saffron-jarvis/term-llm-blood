#!/usr/bin/env python3
"""Decline an explicitly read-capable child in a real chat PTY.

Run: python3 -B tests/agents/test_child_denial.py ./term-llm
"""

import json
import sys

from chat_driver import Chat


AGENT = "denial-reader"
SCOPE = "child-scope"
CHILD_PROMPT = "Read fixture.txt and report its contents."
CHILD_SYSTEM = "DENIAL_CHILD_PROFILE_SENTINEL"
FIXTURE_BYTES = "DENIAL_FIXTURE_CONTENT_SENTINEL"
PARENT_PROMPT = "Try the scoped reader, then list local agents."
FINAL = "Parent finished after denial"
SPAWN_ID = "denial-spawn-1"
LIST_ID = "denial-list-2"
SPAWN_ARGS = {"agent_name": AGENT, "prompt": CHILD_PROMPT, "cwd": SCOPE, "wait": 0}


def check_replay(messages, prefix, call_id, name, args):
    assert messages[:-2] == prefix, messages
    assistant, result = messages[-2:]
    assert assistant["role"] == "assistant", assistant
    call, = assistant["tool_calls"]
    assert (call["id"], call["type"]) == (call_id, "function"), call
    assert call["function"]["name"] == name, call
    assert json.loads(call["function"]["arguments"]) == args, call
    assert (result["role"], result["tool_call_id"]) == ("tool", call_id), result
    return result["content"]


def check():
    turns = [
        {"calls": [(SPAWN_ID, "spawn_agent", SPAWN_ARGS)]},
        {"calls": [(LIST_ID, "list_agents", {})]},
        [FINAL],
    ]
    # Chat isolates HOME/XDG and cwd, and routes only to a loopback HTTP fixture.
    with Chat(args=("--tools", "spawn_agent,read_file"), turns=turns,
              cols=160, rows=32) as s:
        scope = s.root / SCOPE
        scope.mkdir()
        (scope / "fixture.txt").write_text(FIXTURE_BYTES + "\n", encoding="utf-8")
        profile = s.root / ".config" / "term-llm" / "agents" / AGENT
        profile.mkdir(parents=True)
        (profile / "agent.yaml").write_text(
            f"name: {AGENT}\ndescription: Synthetic read-only child\n"
            "tools:\n  enabled: [read_file]\nagents_md: false\n",
            encoding="utf-8",
        )
        (profile / "system.md").write_text(CHILD_SYSTEM + "\n", encoding="utf-8")

        s.send(PARENT_PROMPT + "\r")
        s.expect("Allow spawn_agent?", timeout=8)
        s.expect("Arguments:")
        exact_args = json.dumps(SPAWN_ARGS, separators=(",", ":"))
        s.expect(exact_args)
        s.expect("y/n")
        approval = s.text.split("Allow spawn_agent?", 1)[1].split("y/n", 1)[0]
        note = approval.split(exact_args, 1)[1]
        assert "Scope:" in note, approval
        for expected in ("at most read_file", "cwd", "no extra roots", "same provider"):
            assert expected in note.lower(), approval
        assert SCOPE not in note and CHILD_PROMPT not in note, approval
        assert len(s.requests) == 1, s.requests
        parent = s.requests[0]
        offered = {tool["function"]["name"] for tool in parent["tools"]}
        assert {"spawn_agent", "read_file", "list_agents"} <= offered, offered
        assert parent["messages"][-1] == {"role": "user", "content": PARENT_PROMPT}

        s.send("n")
        s.expect(FINAL, timeout=10)
        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]

        # The only requests were the parent and its two correlated replays.
        assert len(s.requests) == 3, (s.requests, s.text[-900:])
        first, replay, listed = s.requests
        denial = check_replay(replay["messages"], first["messages"],
                              SPAWN_ID, "spawn_agent", SPAWN_ARGS)
        assert "denied by user" in denial.lower(), denial
        empty = check_replay(listed["messages"], replay["messages"],
                             LIST_ID, "list_agents", {})
        assert json.loads(empty) == [], empty
        wire = json.dumps(s.requests)
        assert CHILD_SYSTEM not in wire and CHILD_SYSTEM not in s.text
        assert FIXTURE_BYTES not in wire and FIXTURE_BYTES not in s.text


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    check()
    print("OK: declined scoped child replays denial; no child request, fixture bytes, or agent slot")
