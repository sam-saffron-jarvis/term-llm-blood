#!/usr/bin/env python3
"""Headless ask uses the normalized invocation only for trusted shell grants."""

import json

from ask_driver import Ask, tool


PROFILE = ".config/term-llm/agents/cd-fixture/"
ALLOWED = "cd nested && pwd"
DENIED = "cd nested && pwd && touch denied.marker"


def call(call_id, command):
    return [tool(id=call_id, name="shell", arguments=json.dumps({"command": command}))]


def main():
    files = {PROFILE + "agent.yaml": "name: cd-fixture\ntools: {enabled: [shell]}\nshell: {allow: [pwd]}\n",
             PROFILE + "system.md": "Shell fixture.", "nested/fixture.txt": "fixture"}
    turns = [call("pwd", ALLOWED), call("deny", DENIED), ["Fixture completed."]]
    with Ask(args=("@cd-fixture", "--approval", "prompt"), files=files,
             turns=turns, start=0, gap=0) as fixture:
        assert fixture.finish(timeout=12) == 0, (fixture.stdout, fixture.stderr)
        assert len(fixture.requests) == 3, fixture.requests
        messages = fixture.requests[-1]["messages"]
        receipts = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
        assert str((fixture.root / "nested").resolve()) in receipts["pwd"], receipts
        assert receipts["deny"] == "Error [PERMISSION_DENIED]: interactive approval unavailable", receipts
        replay = {c["id"]: json.loads(c["function"]["arguments"])["command"]
                  for m in messages for c in m.get("tool_calls", [])}
        assert replay == {"pwd": ALLOWED, "deny": DENIED}, replay
        assert not list(fixture.root.rglob("denied.marker")), "denied shell created a file"


if __name__ == "__main__":
    main()
