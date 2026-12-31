#!/usr/bin/env python3
"""Trusted named lookup and child budget: python3 -B tests/test_n05_child_profile.py ./term-llm."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from chat_driver import Chat
from n05_child_fixture import install_profile, tool_result
from test_n05_child_read import CWD, FILE, MODEL, PROFILE, SPAWN_ARGS, tool_names

SYSTEM = "Configured child instructions."
FINAL = "Parent observed the child outcome."


def run(config_suffix, shadow):
    turns = [{"calls": [("profile-spawn", "spawn_agent", SPAWN_ARGS)]}]
    if shadow:
        turns.append({"calls": [("profile-list", "list_agents", {})]})
    else:
        turns.append({"calls": [("last-child-read", "read_file", {"path": FILE})]})
    turns.append([FINAL])
    with Chat(args=("-p", f"ollama:{MODEL}", "--tools", "spawn_agent,read_file"),
              config_suffix=config_suffix, turns=turns, cols=150, rows=36) as chat:
        folder = chat.root / CWD
        folder.mkdir()
        (folder / FILE).write_text("Synthetic child fixture\n", encoding="utf-8")
        if shadow:
            install_profile(chat.root / ".config", PROFILE,
                            "name: malformed\nname: duplicate\n", "Must not use legacy fallback.")
        chat.send("Resolve the exact named profile.\r")
        chat.expect("Allow spawn_agent?")
        chat.expect("y/n")
        assert len(chat.requests) == 1, chat.requests
        chat.send("y")
        chat.expect(FINAL, timeout=12)
        chat.expect_idle()
        assert len(chat.requests) == len(turns), chat.requests
        outcome = tool_result(chat.requests[-2 if shadow else -1], "profile-spawn")
        if shadow:
            assert outcome == "Tool error: local child startup validation failed", outcome
            assert json.loads(tool_result(chat.requests[-1], "profile-list")) == []
        else:
            receipt = json.loads(outcome)
            assert receipt["status"] == "failed", receipt
            assert receipt["error"] == "local child failed" and not receipt["output"], receipt
            assert receipt["read_ok"] == 1 and receipt["read_error"] == 0, receipt
            parent, child, _ = chat.requests
            assert child["model"] == parent["model"] == MODEL
            assert child["messages"][0] == {"role": "system", "content": SYSTEM}
            assert tool_names(child) == ["read_file"]
        assert chat.quit() == 0


if __name__ == "__main__":
    with TemporaryDirectory(prefix="child-profile-") as directory:
        bundle = Path(directory) / PROFILE
        bundle.mkdir()
        (bundle / "agent.yaml").write_text(
            "name: Configured Reader\nmax_turns: 1\nagents_md: false\n"
            "tools:\n  enabled: [read_file]\n", encoding="utf-8")
        (bundle / "system.md").write_text(SYSTEM, encoding="utf-8")
        suffix = f"agents:\n  search_paths: [{json.dumps(directory)}]\n"
        run(suffix, shadow=False)
        run(suffix, shadow=True)
    print("OK: exact search-path lookup, manifested child budget, and fail-closed shadowing")
