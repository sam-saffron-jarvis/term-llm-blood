#!/usr/bin/env python3
"""Chat ask_user single-choice PTY regression:
python3 -B tests/tools/test_tools_user.py ./term-llm.

The model issues one ask_user question with two predefined options. Chat must
show the question and numbered choices, accept the user's keyboard selection of
option 1 confirmed with Enter, then replay exactly one selected answer linked
to the stable tool-call id on the next provider request. ask_user is an
interactive tool, not an approval-gated write/shell tool.
"""

import json
import re
import time

from chat_driver import Chat


CALL_ID = "c1"
HEADER = "Deploy"
QUESTION = "Which channel should I use?"
OPTIONS = [
    {"label": "Stable", "description": "Use the stable release."},
    {"label": "Canary", "description": "Use the canary release."},
]
SELECTED = "Stable"
FINAL = "Final OK"


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (len(s.requests), s.requests, s.text[-900:])


def wait_prompt(s, timeout=8):
    end = time.monotonic() + timeout
    while True:
        s.read(.03)
        visible = s.text
        if (QUESTION in visible and re.search(r'1[.):\]]\s+"?Stable\b', visible)
                and re.search(r'2[.):\]]\s+"?Canary\b', visible)
                and ("other" in visible.lower() or "own answer" in visible.lower()
                     or "custom" in visible.lower())):
            return visible
        if time.monotonic() >= end:
            raise AssertionError(("ask_user prompt not shown", visible[-900:]))


def function_tools(request):
    return {
        entry["function"]["name"]: entry["function"]
        for entry in request.get("tools", [])
        if entry.get("type") == "function" and isinstance(entry.get("function"), dict)
    }


def check_schema(request):
    tools = function_tools(request)
    assert set(tools) == {"ask_user"}, tools
    function = tools["ask_user"]
    assert "questions" in function.get("description", ""), function
    schema = function["parameters"]
    assert schema.get("type") == "object", schema
    assert schema.get("additionalProperties") is False, schema
    assert schema.get("required") == ["questions"], schema
    questions = schema["properties"]["questions"]
    assert questions.get("type") == "array", questions
    assert questions.get("minItems") == 1 and questions.get("maxItems") == 4, questions
    item = questions["items"]
    assert item.get("type") == "object", item
    assert item.get("required") == ["header", "question", "options"], item
    props = item["properties"]
    assert props["header"]["type"] == "string", props
    assert props["question"]["type"] == "string", props
    assert props["multi_select"]["type"] == "boolean", props
    assert props["multi_select"].get("default") is False, props
    options = props["options"]
    assert options.get("type") == "array", options
    assert options.get("minItems") == 2 and options.get("maxItems") == 8, options
    opt = options["items"]
    assert opt.get("type") == "object", opt
    assert opt.get("required") == ["label", "description"], opt
    assert opt["properties"]["label"]["type"] == "string", opt
    assert opt["properties"]["description"]["type"] == "string", opt


def check():
    turns = [
        {"calls": [(CALL_ID, "ask_user", {"questions": [{
            "header": HEADER,
            "question": QUESTION,
            "options": OPTIONS,
        }]})]},
        [FINAL],
    ]
    with Chat(args=("--no-search", "--tools", "ask_user"), turns=turns, start=.08, gap=.06,
              cols=100, rows=30) as s:
        s.send("choose a channel\r")
        visible = wait_prompt(s)
        assert "Allow ask_user?" not in visible, visible[-900:]
        # Both predefined labels and the numbered options are visible.
        assert "Stable" in visible and "Canary" in visible, visible[-900:]

        # Keyboard 1 selects the first option; Enter confirms the prompt.
        s.send("1")
        s.read(.10)
        s.send("\r")
        s.expect(FINAL, timeout=8)
        wait_requests(s, 2)
        initial, followup = s.requests
        check_schema(initial)
        check_schema(followup)

        messages = followup["messages"]
        # The selected exchange is appended contiguously to the conversation.
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        calls = assistant.get("tool_calls") or []
        assert len(calls) == 1, calls
        call = calls[0]
        assert call["id"] == CALL_ID == result.get("tool_call_id"), (call, result)
        assert call["type"] == "function", call
        assert call["function"]["name"] == "ask_user", call
        args = json.loads(call["function"]["arguments"])
        assert args == {"questions": [{
            "header": HEADER, "question": QUESTION, "options": OPTIONS,
        }]}, args

        payload = json.loads(result["content"])
        answers = payload.get("answers")
        assert isinstance(answers, list) and len(answers) == 1, payload
        answer = answers[0]
        assert answer.get("question_index") == 0, answer
        assert answer.get("header") == HEADER, answer
        assert answer.get("selected") == SELECTED, answer
        assert answer.get("is_custom") is False, answer
        assert answer.get("is_multi_select") in (None, False), answer

        s.expect_idle(timeout=6)
        assert s.quit() == 0, s.text[-900:]


if __name__ == "__main__":
    check()
    print("OK: chat ask_user shows numbered choices, accepts 1+Enter, and replays selection")
