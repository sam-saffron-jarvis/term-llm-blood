#!/usr/bin/env python3
"""A managed child can hand over independently without exposing its refusal details to its parent."""
import json

from refusal_fixture import Lab, WHY, answer, events, policy


def function_call(name, args, call_id="delegate"):
    item = {"type": "function_call", "call_id": call_id, "id": f"item-{call_id}", "name": name,
            "arguments": json.dumps(args)}
    return events({"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"status": "completed", "output": [item]}})


def delegate():
    return function_call("spawn_agent", {"agent_name": "worker", "prompt": "child assignment", "timeout": 8})


def receipt(request, call_id="delegate"):
    results = [entry for entry in request["input"] if entry.get("type") == "function_call_output" and entry["call_id"] == call_id]
    return json.loads(results[-1]["output"])


def continue_child(request):
    child = receipt(request)
    assert child["model_handover"]["to_model"] == "backup-model", child
    return function_call("continue_agent", {"agent_id": child["agent_id"], "instructions": "child follow-up", "wait": 8}, "continue")


with Lab() as lab:
    registry = lab.root / "term-llm" / "agents"
    parent = registry / "manager"
    worker = registry / "worker"
    parent.mkdir(parents=True)
    worker.mkdir()
    (parent / "agent.yaml").write_text("name: manager\ntools: {enabled: [spawn_agent, continue_agent]}\nspawn: {allowed_agents: [worker]}\n")
    (worker / "agent.yaml").write_text("name: worker\nmodel: primary:child-model\nmax_turns: 2\nallowed_models: [primary:child-model]\n")
    (worker / "system.md").write_text("Child-only fixture instructions.\n")
    partial = {"type": "response.output_text.delta", "delta": "refused partial"}
    for rule, key, success in [("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False),
                               ("backup", "''", False)]:
        lab.configure([delegate(), policy(before=[partial]), answer("parent answer")],
                      f"    on_refusal: {rule}\n", key=key, target=[answer("child target answer")])
        result = lab.run("ask", "--text", "--no-session", "--yolo", "@manager", "parent assignment")
        assert result.returncode == 0 and b"parent answer" in result.stdout, (result, lab.requests)
        assert lab.sides == (["source", "source", "target", "source"] if success else ["source"] * 3), lab.requests
        child = receipt(lab.requests[-1][1])
        if success:
            assert child["status"] == "completed" and child["output"] == "child target answer", child
            assert "model_handover" in child, (child, result)

            assert child["model_handover"] == {"from_provider": "primary", "from_model": "child-model",
                "to_provider": "backup", "to_model": "backup-model", "refusal": {"type": "cyber", "code": "cyber_policy"}}, child
            assert WHY not in json.dumps(child) and "refused partial" not in json.dumps(child), child
            assert "child assignment" in json.dumps(lab.requests[2][1]) and "parent assignment" not in json.dumps(lab.requests[2][1])
        else:
            assert child["status"] == "failed" and "model_handover" not in child, child
            assert WHY in child["error"], child
            assert ("refusal handover failed" in child["error"]) == (key == "''"), child
    lab.configure([delegate(), policy(), continue_child, answer("final parent answer")],
                  "    on_refusal: backup\n", target=[answer("first child answer"), answer("continued child answer")])
    result = lab.run("ask", "--text", "--session-db", str(lab.root / "sessions.db"), "--yolo", "@manager", "parent assignment")
    assert result.returncode == 0 and b"final parent answer" in result.stdout, (result, lab.requests)
    assert lab.sides == ["source", "source", "target", "source", "target", "source"], (lab.sides, result, receipt(lab.requests[-1][1], "continue"))
    continued = receipt(lab.requests[-1][1], "continue")
    assert continued["output"] == "continued child answer" and "model_handover" not in continued, continued
    assert "child follow-up" in json.dumps(lab.requests[-2][1]) and "first child answer" in json.dumps(lab.requests[-2][1])
print("OK: managed children report the handover privately and continue at the durable target")
