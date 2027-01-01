#!/usr/bin/env python3
"""Exercise trusted prompt rendering through the isolated loopback ask fixture."""

from ask_driver import Ask
from developer_context_fixture import authored_user


BOUNDARY = "## Blood runtime boundary"
ENV_CANARY = "ENV-RENDER-CANARY"
PROJECT_CANARY = "PROJECT-INSTRUCTION-RENDER-CANARY"


def request(agent, question="Fixture task", files=None):
    tree = {"AGENTS.md": PROJECT_CANARY, **(files or {})}
    with Ask(args=("-p", "ollama:fixture", f"@{agent}"), question=question,
             files=tree, env={"NAME": ENV_CANARY}) as session:
        assert session.finish(timeout=4) == 0, (session.stdout, session.stderr)
        assert len(session.requests) == 1, session.requests
        req = session.requests[0]
        # Built-in roles bring their tools; the bare local override declares none.
        local = any(path.endswith("agent.yaml") for path in (files or {}))
        assert bool(req.get("tools")) != local, req.get("tools")
        system, user = req["messages"]
        assert (system["role"], user["role"]) == ("system", "user"), req["messages"]
        for canary in (ENV_CANARY, str(session.root)):
            assert canary not in system["content"], system["content"]
        return system["content"], user["content"]


def check():
    system, _ = request("developer")
    assert "You are a developer agent" in system and "## Your Mission" in system, system
    assert "{{git_repo}}" not in system and BOUNDARY not in system, system
    assert system.endswith("\n\n---\n\n" + PROJECT_CANARY), system

    system, user = request("reviewer", question=None)
    assert "{{git_diff_stat}}" not in system and "No diff summary supplied." not in system, system
    assert authored_user(user) == "Review the current uncommitted changes", user

    system, _ = request("agent-builder")
    for literal in ("{{date}}", "{{git_repo}}", "{{env:NAME}}", "{{agents}}", "{{agent_dir}}"):
        assert literal in system, (literal, system)
    assert "{{!" not in system and "User: not supplied." in system, system
    assert "{{home}}/.config" not in system, system

    system, _ = request("planner")
    assert "{{handover_path}}" not in system and "no handover path available" in system, system
    assert BOUNDARY in system and "script and document-file handover" in system.split(BOUNDARY, 1)[1], system

    local_prompt = "Local override with literal {{custom_example}}."
    system, _ = request("developer", files={
        ".config/term-llm/agents/developer/agent.yaml": "name: developer\n",
        ".config/term-llm/agents/developer/system.md": local_prompt,
    })
    assert local_prompt in system and BOUNDARY not in system, system


if __name__ == "__main__":
    check()
    print("OK: trusted built-in prompt context, escaped examples, runtime boundary and local override")
