#!/usr/bin/env python3
"""Child read opt-in provenance through real PTY approvals.

Run: python3 -B tests/agents/test_child_opt_in.py ./term-llm

Only a literal --tools CSV naming both spawn_agent and read_file can authorize
a read-capable child. Broad all/* exposure and legacy spawn-agent exposure stay
tool-less in the child even with a read-enabled named manifest and explicit
cwd; the literal CSV without cwd also stays tool-less. The parent keeps its
normal advertised inventory in every case.
"""

import json
import re
import time

from chat_driver import Chat


AGENT = "optin-reader"
SYSTEM = "Wave 05 opt-in child profile system"
MODEL = "wave05-optin-parent-model"
CWD = "approved-fixture-root"
PROMPT = "Report one synthetic token."
CALL_ID = "optin-spawn-05"
CONTROLS = {
    "spawn_agent",
    "wait_agent",
    "continue_agent",
    "cancel_agent",
    "list_agents",
}
ALL_TOOL_NAMES = {
    "ask_user",
    "cancel_agent",
    "continue_agent",
    "edit_file",
    "glob",
    "grep",
    "image_generate",
    "initiate_handover",
    "list_agents",
    "manage_workspace",
    "queue_agent",
    "read_file",
    "run_agent_script",
    "shell",
    "show_media",
    "spawn_agent",
    "unified_diff",
    "view_image",
    "wait_agent",
    "wait_for_jobs",
    "write_file",
}


def tool_names(request):
    names = []
    for entry in request.get("tools") or []:
        assert entry.get("type") == "function", entry
        function = entry.get("function")
        assert isinstance(function, dict), entry
        assert isinstance(function.get("parameters"), dict), entry
        name = function.get("name")
        assert isinstance(name, str) and name, entry
        names.append(name)
    assert len(names) == len(set(names)), names
    return names


def expected_parent_tools(selection):
    if selection in ("all", "*"):
        return set(ALL_TOOL_NAMES)
    names = set(CONTROLS)
    if "read_file" in selection.split(","):
        names.update({"read_file", "manage_workspace"})
    return names


def wait_requests(s, count, timeout=15):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-1200:])


def install_fixture(root):
    bundle = root / ".config" / "term-llm" / "agents" / AGENT
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "agent.yaml").write_text(
        "name: Opt-in Reader Fixture\n"
        "description: Synthetic read-enabled child\n"
        "tools:\n"
        "  enabled: [read_file]\n"
        "agents_md: false\n",
        encoding="utf-8",
    )
    (bundle / "system.md").write_text(SYSTEM + "\n", encoding="utf-8")
    cwd = root / CWD
    cwd.mkdir(parents=True, exist_ok=True)
    (cwd / "fixture.txt").write_text("SYNTHETIC-FIXTURE\n", encoding="utf-8")


def run_case(label, selection, extra_args, expected_child_tools):
    spawn_args = {"agent_name": AGENT, "prompt": PROMPT, "wait": 15, **extra_args}
    child_reply = f"CHILD-REPLY-{label}"
    parent_reply = f"PARENT-REPLY-{label}"
    turns = [
        {"calls": [(CALL_ID, "spawn_agent", spawn_args)]},
        [child_reply],
        [parent_reply],
    ]
    with Chat(args=("-p", f"ollama:{MODEL}", "--no-search", "--tools", selection), turns=turns,
              cols=150, rows=42) as s:
        install_fixture(s.root)
        s.send(PROMPT + "\r")
        s.expect("Allow spawn_agent?")
        s.expect("y/n")
        approval = s.text.rsplit("Allow spawn_agent?", 1)[-1].split("y/n", 1)[0]
        argument_block, separator, scope = approval.partition("Scope:")
        assert separator and "Arguments:" in argument_block, (label, approval)
        displayed = re.findall(r"^\| (.*)$", argument_block, flags=re.MULTILINE)
        assert json.loads("".join(displayed)) == spawn_args, (label, approval)
        assert scope.strip(), (label, approval)
        assert PROMPT not in scope, (label, approval)
        if spawn_args.get("cwd"):
            assert spawn_args["cwd"] not in scope, (label, approval)

        assert len(s.requests) == 1, (label, s.requests)
        first = s.requests[0]
        expected_parent = expected_parent_tools(selection)
        parent_names = tool_names(first)
        assert len(parent_names) == len(expected_parent) and set(parent_names) == expected_parent, (
            label, parent_names)
        assert first["model"] == MODEL, (label, first["model"])
        assert first["messages"][-1] == {"role": "user", "content": PROMPT}, (
            label, first["messages"])
        s.read(.25)
        assert len(s.requests) == 1, (label, "child contacted peer before approval", s.requests)
        s.send("y")

        wait_requests(s, 3)
        initial, child, replay = s.requests
        child_names = tool_names(child)
        assert child_names == expected_child_tools, (label, child_names, child)
        if not expected_child_tools:
            assert not child.get("tools"), (label, child.get("tools"))
        assert child["model"] == MODEL, (label, child["model"])
        assert [message["role"] for message in child["messages"]] == ["system", "user"], (
            label, child["messages"])
        assert child["messages"][0]["content"].strip() == SYSTEM, (label, child["messages"])
        assert PROMPT in child["messages"][1]["content"], (label, child["messages"])

        replay_names = tool_names(replay)
        assert len(replay_names) == len(expected_parent) and set(replay_names) == expected_parent, (
            label, replay_names)
        messages = replay["messages"]
        assert messages[:-2] == initial["messages"], (label, messages)
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], (label, messages)
        call, = assistant["tool_calls"]
        assert (call["id"], call["type"], call["function"]["name"]) == (
            CALL_ID, "function", "spawn_agent"), (label, call)
        assert json.loads(call["function"]["arguments"]) == spawn_args, (label, call)
        assert result["tool_call_id"] == CALL_ID, (label, result)
        receipt = json.loads(result["content"])
        assert receipt["status"] == "completed", (label, receipt)
        assert receipt["output"].strip() == child_reply, (label, receipt)
        assert receipt["run_generation"] == 1, (label, receipt)
        assert receipt["read_ok"] == 0 and receipt["read_error"] == 0, (label, receipt)
        assert receipt["agent_id"], (label, receipt)

        s.expect(parent_reply, timeout=10)
        s.expect_idle(timeout=6)
        assert s.quit() == 0, (label, s.text[-900:])


def check():
    cases = [
        ("all", "all", {"cwd": CWD}, []),
        ("wildcard", "*", {"cwd": CWD}, []),
        ("spawn-only", "spawn_agent", {"cwd": CWD}, []),
        ("csv-no-cwd", "spawn_agent,read_file", {}, []),
        ("csv-empty-cwd", "spawn_agent,read_file", {"cwd": ""}, []),
        ("csv-with-cwd-control", "spawn_agent,read_file", {"cwd": CWD}, ["read_file"]),
    ]
    for label, selection, extra_args, expected_child_tools in cases:
        run_case(label, selection, extra_args, expected_child_tools)


if __name__ == "__main__":
    check()
    print("OK: broad or cwd-less exposure keeps the child tool-less while literal CSV opt-in "
          "with cwd advertises only read_file and the parent keeps its normal inventory")
