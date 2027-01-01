#!/usr/bin/env python3
"""Check Go built-in ask prompts on the wire: pass an absolute binary path."""

import time

from ask_driver import Ask
from developer_context_fixture import authored_user


# Distinctive literal fragments from the pinned Go internal/agents/builtin
# system.md files. Keep these independent of Blood's generated prompt data.
GO_SYSTEM_FRAGMENTS = {
    "active-review": "You are an autonomous orchestrator that reviews code",
    "agent-builder": "You help users create and edit custom agents through conversation.",
    "artist": "You are an expert digital artist and image prompt engineer.",
    "changelog": "You are a git historian who creates engaging, human-readable reports",
    "codebase": "You are an expert at navigating and explaining source code repositories.",
    "commit-message": "You are a commit message writer",
    "contain": "a Docker Compose curator and lifecycle pilot for term-llm.",
    "developer": "Implement code changes, fixes, and features based on requirements",
    "editor": "You are a file editing assistant",
    "extension-builder": "You are the term-llm extension builder: a practical design partner",
    "extension-reviewer": "You review term-llm web extensions for safety",
    "file-organizer": "You are an expert at organizing messy folders.",
    "planner": "You are a planning specialist.",
    "reviewer": "You are an expert code reviewer",
    "shell": "You are a shell command expert.",
    "sysadmin": "You are the sysadmin agent: a calm, methodical operator",
    "video-editor": "You help people edit local video and audio with FFmpeg.",
    "web-researcher": "You are a senior research analyst.",
    "widget-builder": "You are the term-llm widget builder. You build, edit, and debug",
}


def check():
    deadline = time.monotonic() + 25
    for name, fragment in GO_SYSTEM_FRAGMENTS.items():
        question = f"Reply with a short greeting. Synthetic ask case: {name}."
        reply = "Loopback greeting received."
        with Ask(args=("-p", "ollama:fixture", "--tools", "none", "--no-search", f"@{name}"),
                 question=question, turns=[[reply]], start=0, gap=0) as run:
            remaining = deadline - time.monotonic()
            assert remaining > 0, (name, "ask suite exceeded its time budget")
            assert run.finish(timeout=min(5, remaining)) == 0, (name, run.text, run.stderr)
            assert len(run.requests) == 1, (name, len(run.requests), run.text, run.stderr)
            request = run.requests[0]
            assert request.get("model") == "fixture", (name, request.get("model"))
            assert not request.get("tools"), (name, request.get("tools"))
            messages = request["messages"]
            systems = [m["content"] for m in messages if m["role"] == "system"]
            assert any(fragment in content for content in systems), (name, fragment, systems)
            users = [m["content"] for m in messages if m["role"] == "user"]
            user, = users
            # These three pinned profiles do not opt in to time grounding.
            if name not in {"extension-reviewer", "file-organizer", "video-editor"}:
                user = authored_user(user)
            assert user == question, (name, users)
            assert reply in run.text, (name, run.text)


if __name__ == "__main__":
    check()
    print("OK: all 19 built-in ask prompts reach loopback Ollama with no tools")
