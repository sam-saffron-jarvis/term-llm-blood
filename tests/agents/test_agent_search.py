#!/usr/bin/env python3
"""Search preferences override YAML and --no-search overrides agent defaults."""

from ask_driver import Ask

BUNDLE = ".config/term-llm/agents/fixture"
SEARCH_TOOLS = {"web_search", "read_url"}


def check():
    files = {f"{BUNDLE}/agent.yaml": "name: fixture\nsearch: true\nagents_md: false\n"}
    pref = "\nagents:\n  preferences:\n    fixture:\n      search: false\n"
    for selector, config, flags, expected in [
        ("@developer", "", (), True),
        ("@fixture", "", (), True),
        ("@fixture", "", ("--no-search",), False),
        ("@fixture", pref, (), False),
        ("@fixture", pref, ("--search",), True),
    ]:
        with Ask(args=(selector, "--tools=none", "--skills=none", *flags), files=files, config_suffix=config) as ask:
            assert ask.finish(5) == 0, ask.stderr
            offered = {entry["function"]["name"] for entry in ask.requests[0].get("tools", [])}
            assert offered & SEARCH_TOOLS == (SEARCH_TOOLS if expected else set()), (selector, flags, offered)
            assert b"does not support search" not in ask.stderr, ask.stderr


if __name__ == "__main__":
    check()
