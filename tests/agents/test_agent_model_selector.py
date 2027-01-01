#!/usr/bin/env python3
"""Profile selectors resolve configured providers without breaking colon tags."""

from ask_driver import Ask

BUNDLE = ".config/term-llm/agents/fixture"


def check():
    cases = [
        ("ollama:requested", "", (), "requested"),
        ("local-tag:7b", "", (), "local-tag:7b"),
        ("plain", "\nagents:\n  preferences:\n    fixture:\n      model: ollama:preferred\n", (), "preferred"),
        ("ollama:requested", "", ("-p", "ollama:cli"), "cli"),
        ("FAST", "    fast_model: quick\n", (), "quick"),
        ("fast", "", ("-p", "ollama:cli"), "cli"),
    ]
    for declared, config, args, expected in cases:
        files = {f"{BUNDLE}/agent.yaml": f"name: fixture\nmodel: {declared}\nagents_md: false\n"}
        with Ask(args=("@fixture", "--tools=none", *args), files=files, config_suffix=config) as ask:
            assert ask.finish(4) == 0, (declared, ask.stderr)
            assert ask.requests[0]["model"] == expected, ask.requests

    # Resolve the qualified route before enforcing the agent's model ceiling.
    files = {f"{BUNDLE}/agent.yaml": "name: fixture\nmodel: ollama:denied\nallowed_models: [ollama:allowed]\n"}
    with Ask(args=("@fixture", "--tools=none"), files=files) as ask:
        assert ask.finish(4) != 0 and not ask.requests, (ask.stdout, ask.stderr)
        assert b"allowed_models" in ask.stderr, ask.stderr


if __name__ == "__main__":
    check()
