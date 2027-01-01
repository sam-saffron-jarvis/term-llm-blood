#!/usr/bin/env python3
"""Run with python3 -B tests/agents/test_builtin_overrides.py /absolute/path/to/term-llm."""

from chat_driver import Chat
from developer_context_fixture import authored_user


PROMPT = "Check this synthetic fixture."
REPLY = "Fixture acknowledged."
MODEL = "overrides-fixture"
DEVELOPER = "You are a developer agent"
CONFIG_SYSTEM = "Synthetic instructions from chat configuration."
CLI_SYSTEM = "Synthetic instructions from the command line."
CONFIG = f"chat:\n  instructions: '{CONFIG_SYSTEM}'\n"
SUBSET = ("--tools", "read_file,grep")


def check(label, args, expected_tools=(), *, system=None):
    # Chat provides an isolated HOME and routes ollama to a loopback-only peer.
    # The peer sends only text, so none of the advertised tools is run.
    # Prompt approval can expose the independent native workspace grant tool.
    with Chat(args=("-p", f"ollama:{MODEL}", "--no-search", "--yolo", "--timeout", "3s", *args),
              turns=[[REPLY]], config_suffix=CONFIG, gap=0) as chat:
        chat.send(PROMPT + "\r")
        chat.expect(REPLY, timeout=4)
        chat.expect_idle(timeout=2)
        assert chat.quit() == 0, (label, chat.text[-900:])
        assert len(chat.requests) == 1, (label, chat.requests)
        request = chat.requests[0]

    assert request["model"] == MODEL, (label, request["model"])
    system_message, user_message = request["messages"]
    assert system_message["role"] == "system", (label, system_message)
    user = user_message["content"]
    assert user_message["role"] == "user", user_message
    if "@developer" in args:
        user = authored_user(user)
    assert user == PROMPT, (label, user_message)
    content = system_message["content"]
    if system is None:
        assert DEVELOPER in content and CONFIG_SYSTEM not in content, (label, content)
    else:
        assert content == system, (label, content)

    # Compare the full wire list, not just inclusion of the requested tools.
    # This catches extra grants (e.g. scripts, child tools, skills or shell),
    # and duplicate grants, without relying on the order of tool definitions.
    if expected_tools:
        names = [entry["function"]["name"] for entry in request["tools"]]
        assert sorted(names) == sorted(expected_tools), (label, names)
    else:
        assert not request.get("tools"), (label, request.get("tools"))


if __name__ == "__main__":
    check("explicit none", ("@developer", "--tools", "none"))
    check("explicit subset", ("@developer", *SUBSET), ("read_file", "grep"))
    check("CLI system override", ("@developer", *SUBSET, "--system-message", CLI_SYSTEM),
          ("read_file", "grep"), system=CLI_SYSTEM)
    check("no profile or tool selection", (), system=CONFIG_SYSTEM)
    print("OK: chat requests respect built-in tool and system-message overrides")
