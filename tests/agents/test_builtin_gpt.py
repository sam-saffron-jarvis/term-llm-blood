#!/usr/bin/env python3
"""Exercise built-in developer policy and prompts through the loopback Responses adapter."""

import json
import sys
from pathlib import Path

from chatgpt_driver import GPT


PROMPT = "Summarize the synthetic latency report."
ROUTE = "chatgpt:gpt-6.2-sol-medium"
ROLE = "You are a developer agent"
MISSION = "Implement code changes, fixes, and features based on requirements or feedback"
FALLBACK = "Synthetic generic ask instructions."


def configure(g, chatgpt_rule):
    text = g.config.read_text(encoding="utf-8")
    assert "default_provider: chatgpt\n" in text, text
    assert "\nproviders:\n" in text, text
    text = text.replace("default_provider: chatgpt\n", "default_provider: ollama\n", 1)
    text = text.replace(
        "\nproviders:\n",
        f'\nproviders:\n  ollama:\n    base_url: "http://127.0.0.1:{g.server.server_port}"\n',
        1,
    )
    allowed = json.dumps(["ollama:*", chatgpt_rule, "agy-bin:gemini-4-neon-high"])
    g.config.write_text(text + f"""ask:
  instructions: {FALLBACK}
agents:
  preferences:
    developer:
      provider: agy-bin
      model: gemini-4-neon-high
      spawn_max_depth: 2
      allowed_models: {allowed}
""", encoding="utf-8")


def ask_developer(g):
    return g.run("ask", "-p", ROUTE, "@developer", PROMPT, timeout=8)


def test_allowed():
    with GPT() as g:
        configure(g, "chatgpt:*")
        result = ask_developer(g)
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout.strip() == b"HELLO-GPT", result.stdout
        assert g.gets >= 1, "ChatGPT provider discovery did not run"
        assert len(g.requests) == 1, g.requests
        body = g.requests[0]
        assert body["model"] == "gpt-6.2-sol", body
        assert body["reasoning"]["effort"] == "medium", body
        # Native Responses adapter sends the system text as a developer input.
        developer = [item["content"] for item in body["input"] if item.get("role") == "developer"]
        assert len(developer) == 1 and not body["instructions"]
        instructions = developer[0]
        assert ROLE in instructions and MISSION in instructions, instructions
        assert "{{git_repo}}" not in instructions, instructions
        assert FALLBACK not in instructions and PROMPT not in instructions, instructions
        user = [item["content"] for item in body["input"] if item.get("role") == "user"]
        assert user == [PROMPT], user
        assert body.get("tools", []) == [], "ask must not implicitly grant built-in tools"


def test_denied():
    with GPT() as g:
        # Keep the preferred agent route permitted but deny the explicit model.
        configure(g, "chatgpt:synthetic-other-model")
        result = ask_developer(g)
        assert result.returncode > 0, (result.returncode, result.stdout, result.stderr)
        assert b"allowed_models" in result.stderr, result.stderr
        assert not result.stdout, result.stdout
        assert g.gets == 0 and not g.headers and not g.requests, (
            "Policy must reject before any provider I/O", g.gets, g.headers, g.requests
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    test_allowed()
    test_denied()
    print("OK: built-in developer instructions reach Responses and model policy gates I/O")
