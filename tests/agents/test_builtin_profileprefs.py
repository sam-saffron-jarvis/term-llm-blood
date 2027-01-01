#!/usr/bin/env python3
"""Developer tool preferences and --tools follow Go's precedence.

Run with:
    python3 -B tests/agents/test_builtin_profileprefs.py /absolute/path/to/term-llm

Each case runs a synthetic ask against the loopback provider in an isolated
HOME. A tools_enabled or tools_disabled preference replaces the built-in
developer lists, as Go's Agent.Merge does, and an explicit --tools replaces
both.
"""

from __future__ import annotations

from pathlib import Path
import sys

from ask_driver import Ask


QUESTION = "List the tools available for this synthetic task."
REPLY = "PREF-OK"

# Local tools shared by the developer and --tools all. Workspace registration,
# search and profile-specific tools are checked separately.
DEVELOPER_ASK_CEILING = frozenset({
    "ask_user",
    "cancel_agent",
    "continue_agent",
    "edit_file",
    "glob",
    "grep",
    "image_generate",
    "list_agents",
    "read_file",
    "shell",
    "show_media",
    "spawn_agent",
    "view_image",
    "wait_agent",
    "write_file",
})

# Local tools enabled by --tools all but not the default developer profile.
OUTSIDE_DEVELOPER_CEILING = frozenset({
    "initiate_handover",
    "queue_agent",
    "run_agent_script",
    "unified_diff",
    "wait_for_jobs",
})


CODE = frozenset({"spawn_script", "wait_script", "cancel_script"})
DERIVED = frozenset({"manage_workspace", "read_url", "web_search"})


def advertised_tools(request):
    tools = request.get("tools") or []
    names = []
    for entry in tools:
        assert isinstance(entry, dict) and entry.get("type") == "function", entry
        function = entry.get("function")
        assert isinstance(function, dict), entry
        name = function.get("name")
        assert isinstance(name, str) and name, entry
        names.append(name)
    assert len(names) == len(set(names)), names
    return set(names)


def request_developer_tools(config_suffix, tools="all"):
    selection = () if tools is None else ("--tools", tools)
    args = (*selection, "--approval", "prompt", "-p", "ollama:fixture", "@developer")
    with Ask(args=args, turns=[[REPLY]], question=QUESTION,
             config_suffix=config_suffix, start=.02, gap=.01) as fixture:
        assert fixture.finish() == 0, (fixture.stdout, fixture.stderr)
        assert len(fixture.requests) == 1, fixture.requests
        request = fixture.requests[0]
    assert request.get("model") == "fixture", request.get("model")
    systems = [message.get("content") for message in request.get("messages", [])
               if message.get("role") == "system"]
    assert systems and all(isinstance(system, str) for system in systems), systems
    system = "\n".join(systems)
    assert "You are a developer agent" in system, system[:500]
    assert "{{git_repo}}" not in system, system[:500]
    return advertised_tools(request)


def config_with(preferences):
    return "agents:\n  use_builtin: true\n" + preferences


def expect_tools(label, actual, expected):
    assert actual == expected, (
        label,
        "advertised", sorted(actual),
        "expected", sorted(expected),
        "unexpected", sorted(actual - expected),
        "missing", sorted(expected - actual),
    )


def check_baseline():
    actual = request_developer_tools(config_with(""), tools=None)
    expect_tools("developer baseline", actual, DEVELOPER_ASK_CEILING | CODE | DERIVED | {"inspect_media", "update_plan"})


def check_explicit_tools_replace_the_profile():
    prefs = "  preferences:\n    developer:\n      tools_enabled: [grep]\n"
    actual = request_developer_tools(config_with(prefs), tools="all")
    expect_tools("--tools all", actual, DEVELOPER_ASK_CEILING | OUTSIDE_DEVELOPER_CEILING | DERIVED)
    actual = request_developer_tools(config_with(prefs), tools="read_file,unified_diff")
    expect_tools("--tools list", actual, {"read_file", "unified_diff"} | DERIVED)


def check_tools_enabled_replaces():
    prefs = "  preferences:\n    developer:\n      tools_enabled: [read_file, unified_diff]\n"
    actual = request_developer_tools(config_with(prefs), tools=None)
    expect_tools("tools_enabled replaces the list", actual, {"read_file", "unified_diff"} | DERIVED)


def check_tools_disabled_replaces():
    # Go clears the enabled list: every standard tool except the disabled ones.
    prefs = "  preferences:\n    developer:\n      tools_disabled: [shell, write_file]\n"
    actual = request_developer_tools(config_with(prefs), tools=None)
    standard = DEVELOPER_ASK_CEILING | OUTSIDE_DEVELOPER_CEILING | DERIVED
    expect_tools("tools_disabled replaces the list", actual, standard - {"shell", "write_file"})


def check_explicit_none_stays_tool_free():
    prefs = "  preferences:\n    developer:\n      tools_enabled: [read_file, grep]\n      search: false\n"
    actual = request_developer_tools(config_with(prefs), tools="none")
    expect_tools("preferences cannot add tools to --tools none", actual, set())


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check_baseline()
    check_explicit_tools_replace_the_profile()
    check_tools_enabled_replaces()
    check_tools_disabled_replaces()
    check_explicit_none_stays_tool_free()
    print("ok: developer tool preferences replace the profile's lists; --tools replaces both")


if __name__ == "__main__":
    main()
