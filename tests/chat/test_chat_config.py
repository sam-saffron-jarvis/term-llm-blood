#!/usr/bin/env python3
"""Check chat config overrides and CLI provider precedence.

Run with python3 -B tests/chat/test_chat_config.py ./term-llm.
"""

from time import monotonic

from chat_driver import Chat


ANSWER = "CONFIG-READY"
QUESTION = "Configuration check"
FILE_MODEL = "chat-file-model:tag"
CLI_MODEL = "chat-cli-model:tag"
INSTRUCTIONS = "Synthetic chat config instructions: reply briefly."
CONFIG = (
    "chat:\n"
    f'  model: "{FILE_MODEL}"\n'
    f'  instructions: "{INSTRUCTIONS}"\n'
)


def system_prompt(request):
    parts = []
    for message in request.get("messages", []):
        if message.get("role") != "system":
            continue
        content = message.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content
                if isinstance(part, dict)
            )
        if isinstance(content, str):
            parts.append(content)
    return "\n".join(parts)


def check(args, expected_model):
    with Chat(args=args, turns=[[ANSWER]], start=.08, gap=.06,
              cols=80, rows=24, env=None, config_suffix=CONFIG) as s:
        s.send(QUESTION + "\r")
        # Wait for the answer, not the echoed user prompt, then inspect the wire.
        s.expect(ANSWER, timeout=5)
        deadline = monotonic() + 3
        while len(s.requests) < 1 and monotonic() < deadline:
            s.read(.025)
        assert len(s.requests) == 1, s.requests
        request = s.requests[0]
        assert request.get("model") == expected_model, request.get("model")
        prompt = system_prompt(request)
        assert INSTRUCTIONS in prompt, prompt
        users = [m.get("content") for m in request.get("messages", [])
                 if m.get("role") == "user"]
        assert users == [QUESTION], users
        assert s.quit() == 0, s.text
        assert len(s.requests) == 1, s.requests


# The config file's chat.model and chat.instructions govern the default launch.
check((), FILE_MODEL)
# -p ollama:NAME overrides only the model; the configured prompt still applies.
check(("-p", f"ollama:{CLI_MODEL}"), CLI_MODEL)

print("OK: chat config model and instructions apply, and -p overrides the file model")
