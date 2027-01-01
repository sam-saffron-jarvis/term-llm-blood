#!/usr/bin/env python3
"""A13 opencode-go profile model overrides on the native wire.

Run: python3 -B tests/opencode/test_chat_wire_profiles.py /absolute/path/to/term-llm

Only the synthetic loopback fixture from opencode_fixture is used: isolated HOME/XDG
directories, a copied executable without its SDK sibling, and synthetic
credentials. Named Go YAML agent profiles and agents.preferences override the
model selected under opencode-go; the chosen profile model and effort suffix
must reach the native Chat Completions wire as the exact model and
reasoning_effort, while an explicit CLI selector still wins over profile
defaults.
"""

from __future__ import annotations

import sys
from pathlib import Path

from opencode_fixture import OC, answer


PROMPT = "profile wire check"
CHAT_PATH = "/fixture/oc/chat/completions"
SYSTEM = "A13 profile system fixture."


def profile_manifest(name: str, model: str) -> str:
    return (
        f"name: {name}\n"
        "description: Synthetic opencode-go profile fixture\n"
        "provider: opencode-go\n"
        f"model: {model}\n"
        "agents_md: false\n"
    )


def write_profile(f, name: str, model: str) -> None:
    bundle = f.config.parent / "agents" / name
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "agent.yaml").write_text(
        profile_manifest(name, model), encoding="utf-8"
    )
    (bundle / "system.md").write_text(SYSTEM + "\n", encoding="utf-8")


def check_case(f, label: str, name: str, extra: tuple[str, ...],
               wire_model: str, effort: str) -> None:
    reply = f"A13-PROFILE-OK {label}"
    f.turns.append(answer(reply))
    before = len(f.posts)
    result = f.run(
        "ask", "--text", "--no-spinner", *extra, f"@{name}", PROMPT
    )
    assert result.returncode == 0, (
        label, result.returncode, result.stdout, result.stderr
    )
    assert result.stdout.strip() == reply, (label, result.stdout, result.stderr)

    posts = f.posts[before:]
    assert len(posts) == 1, (label, len(posts), posts)
    post = posts[0]
    assert post["method"] == "POST", (label, post)
    assert post["path"] == CHAT_PATH, (label, post["path"])
    body = post["body"]
    assert isinstance(body, dict), (label, body)
    assert body.get("model") == wire_model, (
        label, body.get("model"), wire_model, body
    )
    assert body.get("reasoning_effort") == effort, (
        label, body.get("reasoning_effort"), effort, body
    )
    assert body.get("stream") is True, (label, body)
    messages = body.get("messages")
    assert isinstance(messages, list), (label, messages)
    users = [
        message.get("content")
        for message in messages
        if isinstance(message, dict) and message.get("role") == "user"
    ]
    assert users and PROMPT in str(users[-1]), (label, users)


def check(f) -> None:
    # The fixture copies the executable alone, so a successful ask cannot
    # have delegated the request to the Go SDK sibling.
    assert not (f.binary.parent / "term-llm-provider-sdk").exists()

    write_profile(f, "reviewer", "glm-5.4-high")
    write_profile(f, "overridden", "glm-5.3")
    write_profile(f, "selector", "glm-5.4-high")

    # Go YAML profile preferences override the manifest model for the same
    # named agent while opencode-go stays selected.
    f.config.write_text(
        f.config.read_text(encoding="utf-8")
        + "agents:\n"
          "  preferences:\n"
          "    overridden:\n"
          "      model: kimi-k3.2-flash-max\n",
        encoding="utf-8",
    )

    check_case(
        f, "manifest", "reviewer", (), "glm-5.4", "high"
    )
    check_case(
        f, "preferences", "overridden", (), "kimi-k3.2-flash", "max"
    )
    check_case(
        f,
        "selector",
        "selector",
        ("-p", "opencode-go:minimax-m4-xhigh"),
        "minimax-m4",
        "xhigh",
    )
    assert len(f.posts) == 3, len(f.posts)


def main() -> None:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"not an executable file: {binary}")
    with OC(binary) as f:
        check(f)
    print(
        "OK: opencode-go profiles resolve manifest and Go YAML preference "
        "model overrides to the native wire"
    )


if __name__ == "__main__":
    main()
