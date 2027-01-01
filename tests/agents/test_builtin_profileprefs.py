#!/usr/bin/env python3
"""Developer tool preferences narrow ask --tools all without granting tools.

Run with:
    python3 -B tests/agents/test_builtin_profileprefs.py /absolute/path/to/term-llm

Each case runs a synthetic ask against the loopback provider in an isolated
HOME. agents.preferences.developer tools_enabled/tools_disabled may only
intersect the built-in developer tool ceiling: denied tools must be absent,
permitted tools must remain, and neither preference may grant a tool outside
the ceiling or restore tools when the CLI explicitly selects none.
"""

from __future__ import annotations

from pathlib import Path
import sys

from ask_driver import Ask


QUESTION = "List the tools available for this synthetic task."
REPLY = "PREF-OK"

# Native ask --tools all names enabled by the bundled developer profile
# (its supported Go tools, including script/agent wait/cancel companions,
# intersected with the 21-tool native ask catalog).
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

# Native ask --tools all names outside the bundled developer ceiling.
OUTSIDE_DEVELOPER_CEILING = frozenset({
    "initiate_handover",
    "manage_workspace",
    "queue_agent",
    "run_agent_script",
    "unified_diff",
    "wait_for_jobs",
})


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
    args = ("--tools", tools, "-p", "ollama:fixture", "@developer")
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
    actual = request_developer_tools(config_with(""))
    expect_tools("developer --tools all baseline", actual, DEVELOPER_ASK_CEILING)
    assert OUTSIDE_DEVELOPER_CEILING.isdisjoint(actual), (
        "baseline granted tools outside the developer ceiling",
        sorted(actual & OUTSIDE_DEVELOPER_CEILING),
    )


def check_tools_enabled_restricts():
    prefs = (
        "  preferences:\n"
        "    developer:\n"
        "      tools_enabled: [read_file, grep]\n"
    )
    actual = request_developer_tools(config_with(prefs))
    expect_tools("tools_enabled allowlist", actual, {"read_file", "grep"})
    assert {"read_file", "grep"} <= actual, actual
    assert {"shell", "write_file", "spawn_agent", "glob", "edit_file"}.isdisjoint(actual), actual


def check_tools_enabled_does_not_widen():
    prefs = (
        "  preferences:\n"
        "    developer:\n"
        "      tools_enabled: [read_file, unified_diff, manage_workspace]\n"
    )
    actual = request_developer_tools(config_with(prefs))
    expect_tools(
        "tools_enabled cannot grant tools outside the developer ceiling",
        actual,
        {"read_file"},
    )
    assert {"unified_diff", "manage_workspace"} <= OUTSIDE_DEVELOPER_CEILING
    assert {"unified_diff", "manage_workspace"}.isdisjoint(actual), actual


def check_tools_disabled_restricts_without_widening():
    prefs = (
        "  preferences:\n"
        "    developer:\n"
        "      tools_disabled: [shell, write_file]\n"
    )
    actual = request_developer_tools(config_with(prefs))
    expected = DEVELOPER_ASK_CEILING - {"shell", "write_file"}
    expect_tools("tools_disabled denylist", actual, expected)
    assert {"shell", "write_file"}.isdisjoint(actual), actual
    assert {"read_file", "grep", "glob", "edit_file", "spawn_agent"} <= actual, actual
    assert OUTSIDE_DEVELOPER_CEILING.isdisjoint(actual), (
        "tools_disabled widened past the developer ceiling",
        sorted(actual & OUTSIDE_DEVELOPER_CEILING),
    )


def check_explicit_none_stays_tool_free():
    prefs = (
        "  preferences:\n"
        "    developer:\n"
        "      tools_enabled: [read_file, grep]\n"
    )
    actual = request_developer_tools(config_with(prefs), tools="none")
    expect_tools("preferences cannot add tools to --tools none", actual, set())


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check_baseline()
    check_tools_enabled_restricts()
    check_tools_enabled_does_not_widen()
    check_tools_disabled_restricts_without_widening()
    check_explicit_none_stays_tool_free()
    print(
        "ok: developer tools_enabled/tools_disabled preferences restrict ask --tools all "
        "without granting tools beyond the built-in ceiling"
    )


if __name__ == "__main__":
    main()
