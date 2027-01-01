#!/usr/bin/env python3
"""Go engine mixed tool batches retain ordered failures and first IDs."""

import json

from ask_driver import Ask, tool


def check():
    # Go TestInvalidToolArgsRecovery_MixedBatchPreservesOrder,
    # TestEngineDedupesToolCallsByID and TestUnknownToolFollowup.
    calls = [
        tool(id="bad", name="glob", arguments="{", index=0),
        tool(id="unregistered", name="write_file", index=1,
             arguments=json.dumps({"path": "marker.txt", "content": "unexpected"})),
        tool(id="good", name="glob", arguments='{"pattern":"*.rb"}', index=2),
        tool(id="good", name="invented", arguments="{}", index=3),
    ]
    with Ask(args=("--tools", "glob"), turns=[calls, ["Recovered."]],
             files={"sentinel.rb": "content"}, gap=.01, start=.01) as fixture:
        code = fixture.finish(timeout=8)
        assert code == 0, (code, fixture.stdout, fixture.stderr)
        assert len(fixture.requests) == 2, fixture.requests
        assistant, *results = fixture.requests[1]["messages"][-4:]
        assert assistant["role"] == "assistant", assistant
        assert [c["id"] for c in assistant["tool_calls"]] == ["bad", "unregistered", "good"], assistant
        assert assistant["tool_calls"][0]["function"]["arguments"] == "{}", assistant
        assert [(m["role"], m["tool_call_id"]) for m in results] == [
            ("tool", "bad"), ("tool", "unregistered"), ("tool", "good")
        ], results
        assert results[0]["content"].startswith('Error: invalid JSON arguments for tool "glob"'), results
        assert "the call was NOT executed" in results[0]["content"], results
        assert results[1]["content"] == "Error: tool not registered: write_file", results
        assert "sentinel.rb" in results[2]["content"], results
        assert not (fixture.root / "marker.txt").exists()


if __name__ == "__main__":
    check()
    print("OK: malformed, unknown and valid tool results retain dispatch order")
