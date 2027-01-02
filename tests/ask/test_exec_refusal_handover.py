#!/usr/bin/env python3
"""Exec hands over the request, not permission to execute a suggestion."""
import json

from refusal_fixture import Lab, WHY, events, policy

command = "touch exec-handover-must-not-run"
item = {"type": "function_call", "call_id": "suggestions", "id": "item-1", "name": "suggest_commands",
        "arguments": json.dumps({"suggestions": [{"command": command, "explanation": "fixture", "likelihood": 10}]})}
proposal = events({"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"status": "completed", "output": [item]}})
with Lab() as lab:
    for rule, key, success in [("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False),
                               ("backup", "''", False)]:
        lab.configure([policy()], f"    on_refusal: {rule}\n", key=key, target=[proposal])
        result = lab.run("exec", "--print-only", "--auto-pick", "--max", "1", "Suggest the fixture command")
        assert (result.returncode == 0) == success, result
        assert not (lab.root / "exec-handover-must-not-run").exists()
        if success:
            assert result.stdout.strip() == command.encode() and lab.sides == ["source", "target"], result
            assert lab.requests[0][1]["input"] == lab.requests[1][1]["input"], lab.requests
        else:
            assert lab.sides == ["source"] and WHY.encode() in result.stderr, result
            assert (b"refusal handover failed" in result.stderr) == (key == "''"), result
    lab.configure([policy()], "    on_refusal: backup\n", target=[proposal])
    denied = lab.run("exec", "Suggest the fixture command")
    assert denied.returncode != 0 and not lab.requests, denied
    assert not (lab.root / "exec-handover-must-not-run").exists()
print("OK: exec handover respects exact routes, target-open failure and execution approval")
