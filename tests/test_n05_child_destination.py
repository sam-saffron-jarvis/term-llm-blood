#!/usr/bin/env python3
"""Check child destination pinning over two synthetic loopback transports."""

import json

from chat_driver import Chat
from gpt_driver import GPT
from n05_child_fixture import tool_result
from test_lt_gpt import result_items
from test_n05_child_read import (
    MODEL, NUMBERED, QUESTION, READ_ARGS, SPAWN_ARGS, install_fixture,
)

CALL = "child-destination"
READ = "destination-read"
FINAL = "Parent kept its approved destination."
ERROR = "Tool error: local child startup validation failed"
TOOLS = ("--tools", "spawn_agent,read_file")


def approval(chat):
    install_fixture(chat.root)
    chat.send(QUESTION + "\r")
    chat.expect("Allow spawn_agent?")
    chat.expect("y/n")


def finish(chat):
    chat.expect(FINAL, timeout=15)
    chat.expect_idle()
    assert chat.quit() == 0


def replace_port(config, old, new):
    original = config.read_text(encoding="utf-8")
    before = f"127.0.0.1:{old}"
    assert original.count(before) == 1, original
    config.write_text(original.replace(before, f"127.0.0.1:{new}"), encoding="utf-8")


def ollama_change():
    parent_turns = [{"calls": [(CALL, "spawn_agent", SPAWN_ARGS)]}, [FINAL]]
    changed_turns = [{"calls": [(READ, "read_file", READ_ARGS)]}, ["Wrong loopback."]]
    with Chat(turns=changed_turns) as alternate, Chat(
        args=("-p", f"ollama:{MODEL}", *TOOLS), turns=parent_turns, cols=150, rows=42,
    ) as parent:
        approval(parent)
        assert len(parent.requests) == 1 and not alternate.requests
        replace_port(parent.root / ".config/term-llm/config.yaml",
                     parent._server.server_port, alternate._server.server_port)
        parent.send("y")
        finish(parent)
        initial, replay = parent.requests
        assert initial["model"] == replay["model"] == MODEL
        assert tool_result(replay, CALL) == ERROR, replay
        assert not alternate.requests, alternate.requests
        assert alternate.quit() == 0


def responses_call(call_id, name, args):
    item = dict(type="function_call", id="fc_" + call_id, call_id=call_id,
                name=name, arguments=json.dumps(args), status="completed")
    return [
        dict(type="response.output_item.added", output_index=0,
             item={**item, "arguments": "", "status": "in_progress"}),
        dict(type="response.output_item.done", output_index=0, item=item),
        dict(type="response.completed", response=dict(
            id="response_" + call_id, status="completed", output=[item])),
    ]


def gpt_transport(change_root):
    with GPT() as first, GPT() as alternate:
        spawn = responses_call(CALL, "spawn_agent", SPAWN_ARGS)
        read = responses_call(READ, "read_file", READ_ARGS)
        first.turns = [spawn, FINAL] if change_root else [spawn, read, "Scoped child done.", FINAL]
        alternate.turns = [read, "Wrong Responses destination."]
        with Chat(args=("-p", "chatgpt:gpt-6.2-sol-medium", *TOOLS), cols=150, rows=42,
                  env={"TERM_LLM_CONFIG": str(first.config)}) as chat:
            approval(chat)
            assert first.gets == 1 and len(first.requests) == 1
            assert alternate.gets == 0 and not alternate.requests
            if change_root:
                replace_port(first.config, first.server.server_port, alternate.server.server_port)
            else:
                # The parent already resolved the mount. A child must not
                # rediscover this newly advertised mount even on the same host.
                first.discovery["providers"][0]["routes"][0]["local_prefix"] = "/replacement/"
            chat.send("y")
            finish(chat)
        assert first.gets == 1 and alternate.gets == 0 and not alternate.headers
        assert len(first.requests) == len(first.turns), first.requests
        result, = result_items(first.requests[-1])
        assert result["call_id"] == CALL, result
        if change_root:
            assert result["output"] == ERROR, result
        else:
            assert [t["name"] for t in first.requests[1]["tools"]] == ["read_file"]
            child_read, = result_items(first.requests[2])
            assert (child_read["call_id"], child_read["output"]) == (READ, NUMBERED), child_read
            receipt = json.loads(result["output"])
            assert (receipt["status"], receipt["read_ok"], receipt["read_error"]) == ("completed", 1, 0)
            assert receipt["output"].strip() == "Scoped child done.", receipt


if __name__ == "__main__":
    ollama_change()
    gpt_transport(change_root=True)
    gpt_transport(change_root=False)
    print("OK: changed Ollama and ChatGPT roots get no child traffic; the pinned Responses mount still reads and replays")
