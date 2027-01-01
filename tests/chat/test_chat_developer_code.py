#!/usr/bin/env python3
"""Loopback PTY coverage for developer Code Mode, approval, steering and Stop."""

import json
from pathlib import Path
import sys
import tempfile
import time

from ask_driver import tool
from chat_driver import Chat
from chat_session_fixture import OfflineChat


def call(name, arguments, call_id="c1"):
    return {"calls": [(call_id, name, arguments)]}


def tool_names(request):
    return {tool["function"]["name"] for tool in request["tools"]}


def check_developer_code(binary):
    with tempfile.TemporaryDirectory(prefix="chat-developer-code-") as temp:
        with OfflineChat(binary, Path(temp).resolve(), rows=30, cols=120) as fixture:
            fixture.tool("spawn_script", {"code": 'text("cell " + "result")'})
            fixture.reply("Developer cell finished.")
            with fixture.launch("-p", "ollama:fixture:latest", "@developer") as tty:
                tty.expect_idle()
                tty.send(b"Run a developer script.\r")
                tty.expect("Developer cell finished.")
                names = tool_names(fixture.wait_request(0))
                assert {"spawn_script", "wait_script", "cancel_script",
                        "spawn_agent", "wait_agent", "cancel_agent", "list_agents",
                        "continue_agent"} <= names, names
                assert "swarm_run" not in names, names
                result = fixture.wait_request(1)["messages"][-1]
                assert result["role"] == "tool" and result["tool_call_id"] == "call-0", result
                assert "cell result" in result["content"], result
                tty.send(b"/quit\r")


def check_nested_denial():
    path = "denied-cell-write.txt"
    code = f"const r = await tools.write_file({{path:'{path}',content:'not approved'}}); text(r.isError);"
    with Chat(("@developer", "--approval", "prompt"),
              [call("spawn_script", {"code": code, "label": "review nested write"}),
               ["Parent observed the denial."]], cols=140, rows=36, gap=.03) as tty:
        tty.send("Check a synthetic write.\r")
        tty.expect("y/n")
        assert not (tty.root / path).exists(), "write executed before approval"
        tty.send("n")
        tty.expect("Parent observed the denial.")
        tty.expect_idle()
        assert len(tty.requests) == 2, tty.requests
        receipt = tty.requests[-1]["messages"][-1]["content"]
        assert receipt.startswith("true\n"), receipt
        assert not (tty.root / path).exists(), "denied nested write executed"
        assert "write_file" in tty.text and "cell: c1" in tty.text, tty.text[-3000:]
        assert tty.quit() == 0


def check_cell_steering():
    with Chat(("@developer", "--yolo"),
              [call("spawn_script", {"code": "await sleep(850); text('slow receipt')", "label": "waiting for guidance"}),
               ["The guided result is ready."]], cols=125, rows=34, gap=.04) as tty:
        tty.send("Run the slow fixture.\r")
        tty.expect("waiting for guidance")
        tty.send("Include the fixture status.\r")
        tty.expect("The guided result is ready.")
        tty.expect_idle()
        assert len(tty.requests) == 2, tty.requests
        tool, user = tty.requests[-1]["messages"][-2:]
        assert tool["role"] == "tool" and tool["tool_call_id"] == "c1", tool
        assert "slow receipt" in tool["content"], tool
        assert user["role"] == "user" and user["content"].endswith("Include the fixture status."), user
        assert tty.quit() == 0


def check_child_write(nested):
    path = "child-write.txt"
    args = {"agent_name": "developer", "prompt": "Write the local fixture."}
    if nested:
        source = f"return (await tools.spawn_agent({json.dumps(args)})).text;"
        launch = call("spawn_script", {"code": source, "label": "delegate inside cell"})
    else:
        launch = call("spawn_agent", args)
    write = call("write_file", {"path": path, "content": "child wrote this\n"}, "child-write")
    with Chat(("@developer", "--yolo"),
              [launch, write, ["Child wrote the fixture."], ["Parent collected the child."]],
              cols=135, rows=35, gap=.04) as tty:
        tty.send("Ask a child to write a fixture.\r")
        tty.expect("Parent collected the child.")
        tty.expect_idle()
        assert len(tty.requests) == 4, len(tty.requests)
        assert "write_file" in tool_names(tty.requests[1])
        # Go's spawn tool returns a lifecycle receipt (it can be running),
        # not an implicit wait for the child's final answer. The child ran its
        # write exactly once; terminal collection is covered by wait_agent tests.
        content = tty.requests[-1]["messages"][-1]["content"]
        receipt = json.loads(content.split("\n", 1)[0] if nested else content)
        assert receipt["agent_id"] and receipt["status"] in {"queued", "running", "completed"}, receipt
        assert (tty.root / path).read_text() == "child wrote this\n"
        assert tty.quit() == 0


def check_stop_during_child(swarm):
    path = "cancelled-child-write.txt"
    assignment = {"agent_name": "developer", "prompt": "Run the slow child fixture."}
    if swarm:
        code = "return await swarm.run({agents:[{agent:'developer',prompt:'Run the slow child fixture.'}]});"
        launch = call("spawn_script", {"code": code, "label": "slow team"})
    else:
        launch = call("spawn_agent", {**assignment, "label": "slow child"})
    pause = ["child still streaming "] * 12
    # SSE emits the child preamble well before the eventual write call.
    slow_child = pause + [tool("late", "write_file", json.dumps({"path": path, "content": "late child effect"}))]
    with Chat(("@developer", "--yolo"),
              [launch, slow_child, ["Clean follow-up after Stop."]], cols=135, rows=35, gap=.22) as tty:
        tty.send("Start the slow team fixture.\r")
        deadline = time.monotonic() + 8
        while len(tty.requests) < 2 and time.monotonic() < deadline:
            tty.read(.04)
        assert len(tty.requests) == 2, (len(tty.requests), tty.text[-2500:])
        child_tools = tool_names(tty.requests[1])
        assert ("board_read" in child_tools) == swarm, child_tools
        assert "write_file" in child_tools, child_tools
        tty.send("\x1b")
        tty.expect("Cancelled", timeout=3)
        tty.expect_idle()
        assert len(tty.requests) == 2, "interrupted cell was replayed to provider"
        tty.send("Send a clean follow-up.\r")
        tty.expect("Clean follow-up after Stop.")
        tty.expect_idle()
        assert len(tty.requests) == 3, tty.requests
        assert not (tty.root / path).exists(), "cancelled worker changed the workspace"
        assert tty.quit() == 0


if __name__ == "__main__":
    check_developer_code(sys.argv[1])
    check_nested_denial()
    check_cell_steering()
    check_child_write(nested=False)
    check_child_write(nested=True)
    check_stop_during_child(swarm=False)
    check_stop_during_child(swarm=True)
    print("OK: developer tool admission, denied nested write, live steering, and child/swarm Stop")
