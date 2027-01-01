#!/usr/bin/env python3
"""Run with python3 -B tests/agents/test_builtin_developer_chat.py /absolute/path/to/term-llm."""

import json

from chat_driver import Chat


MODEL = "qwen3.5:9b"
PREFERRED_MODEL = "gemini-4-neon-high"
FALLBACK_SYSTEM = "A09-FALLBACK-INSTRUCTIONS"
CONFIG = f"""\
chat:
  instructions: {FALLBACK_SYSTEM}
agents:
  preferences:
    developer:
      provider: agy-bin
      model: {PREFERRED_MODEL}
      spawn_max_depth: 2
      allowed_models: ['ollama:*', 'chatgpt:*', 'agy-bin:{PREFERRED_MODEL}']
"""
SYSTEM_INTRO = "You are a developer agent"
SYSTEM_MISSION = "Implement code changes, fixes, and features"
FIRST = "Check line 2 of the workspace note."
SECOND = "What did you check?"
FIRST_REPLY = "Checked the requested line."
SECOND_REPLY = "I checked line two."
CALL_ID = "a09-note"
SELECTED = "a09-selected-note"
UNSELECTED = "a09-private-note"
NATIVE_TOOLS = {"read_file", "write_file", "edit_file", "glob", "grep", "shell", "ask_user"}


def dialogue(request):
    return [(m["role"], m["content"]) for m in request["messages"]
            if m["role"] == "user" or (m["role"] == "assistant" and not m.get("tool_calls"))]


def check_developer_chat():
    turns = []
    with Chat(args=("-p", f"ollama:{MODEL}", "@developer"), turns=turns,
              gap=0, cols=100, rows=30, config_suffix=CONFIG) as chat:
        note = chat.root.resolve() / "workspace-note.txt"
        note_body = f"{UNSELECTED}\n{SELECTED}\n"
        note.write_text(note_body, encoding="utf-8")
        arguments = {"path": str(note), "start_line": 2, "end_line": 2}
        turns.extend([
            {"calls": [(CALL_ID, "read_file", arguments)]},
            [FIRST_REPLY],
            [SECOND_REPLY],
        ])
        assert not chat.requests, chat.requests

        chat.send(FIRST + "\r")
        chat.expect(FIRST_REPLY)
        # A reply can paint before its SSE DONE is processed. Drain it before
        # sending Enter, which is ignored while a transfer is still active.
        chat.read(.25)
        assert len(chat.requests) == 2, chat.requests
        chat.send(SECOND + "\r")
        chat.expect(SECOND_REPLY)
        chat.read(.25)
        assert chat.quit() == 0, chat.text[-900:]
        assert len(chat.requests) == 3, chat.requests
        initial, continuation, followup = chat.requests

        systems = []
        for request in chat.requests:
            assert request["model"] == MODEL, request["model"]
            functions = set()
            for tool in request["tools"]:
                assert tool["type"] == "function", tool
                functions.add(tool["function"]["name"])
            # The embedded role supplies native tools, not script/agent, web,
            # skill discovery or other capabilities from the Go manifest.
            assert {"read_file", "edit_file"} <= functions <= NATIVE_TOOLS, functions
            prompts = [m["content"] for m in request["messages"] if m["role"] == "system"]
            assert len(prompts) == 1, prompts
            assert SYSTEM_INTRO in prompts[0] and SYSTEM_MISSION in prompts[0], prompts
            systems.extend(prompts)
            wire = json.dumps(request)
            for private in ("{{git_repo}}", FALLBACK_SYSTEM, PREFERRED_MODEL, UNSELECTED):
                assert private not in wire, (private, wire)
        assert systems[0] == systems[1] == systems[2], systems

        assert dialogue(initial) == dialogue(continuation) == [("user", FIRST)]
        assert continuation["messages"][:-2] == initial["messages"]
        assistant, result = continuation["messages"][-2:]
        assert assistant["role"] == "assistant", assistant
        call, = assistant["tool_calls"]
        assert call["id"] == result["tool_call_id"] == CALL_ID, (call, result)
        assert call["function"]["name"] == "read_file", call
        assert json.loads(call["function"]["arguments"]) == arguments, call
        assert result["role"] == "tool" and result["content"] == f"2: {SELECTED}", result
        assert SELECTED not in json.dumps(initial), initial
        assert dialogue(followup) == [("user", FIRST), ("assistant", FIRST_REPLY), ("user", SECOND)]

        for private in (SYSTEM_INTRO, SYSTEM_MISSION, FALLBACK_SYSTEM, PREFERRED_MODEL, UNSELECTED):
            assert private not in chat.text, (private, chat.text[-900:])
        assert note.read_text(encoding="utf-8") == note_body


if __name__ == "__main__":
    check_developer_chat()
    print("OK: built-in developer chat uses the CLI route, scoped tools, and two-turn history")
