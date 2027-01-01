#!/usr/bin/env python3
"""Named installed profile, real chat PTY, synthetic loopback inference.

Run with python3 -B tests/agents/test_profile_scope_journey.py /absolute/path/to/term-llm.
Pass --expect-settings-rejection to prove the same journey reproduces the old error.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile

from chat_driver import _visible
from chat_session_fixture import OfflineChat, Screen, Terminal


AGENT = "scope-observatory"
MODEL = "fixture:latest"
SYSTEM_INTRO = "You are the synthetic Observatory guide."
CHAT_PLATFORM = "Chat platform: speak directly to the observatory visitor."
NONCHAT = ("Telegram platform", "Web platform", "Jobs platform")
FALLBACK = "Generic chat fallback"
INACTIVE = "Agent features inactive in native chat:"
INACTIVE_LABELS = ("shell auto-run", "spawn settings", "custom tools", "memory insights",
                   "web search", "session recall")
QUESTIONS = ("What beacon is logged in the recent log?", "Which room is listed in the core log?")
REPLIES = ("The log records the amber beacon.", "The core log lists the Moon Room.")
ROWS, COLS = 30, 128


def padded(intro, paragraph, size):
    # Realistic profile sizes without copying text from any real bundle.
    return intro + "\n\n" + (paragraph + "\n\n") * (size // (len(paragraph) + 2)) + "End of entry."


MEMORY = {
    "personality": padded("Personality: patient and curious.",
                          "Use familiar words when describing astronomical observations.", 3000),
    "core": padded("Core notes: the Moon Room is on the first floor.",
                   "Record the date as {{date}} when making a sample form.", 3000),
    "recent": padded("Recent entry: the amber beacon was logged at dusk.",
                     "Cloud cover shifted after sunset; no sample was taken today.", 10000),
}
SYSTEM = padded(SYSTEM_INTRO,
                "Use the exhibit notes to describe the observatory to visitors.", 19000) + """

Facts: {{weekday}} | {{date}} | {{timezone}} | {{provider_model}} | {{home}}

Personality notes:
{{file:memory/personality.md}}

Core notes:
{{file:memory/core.md}}

Recent notes:
{{file:memory/recent.md}}
"""


def manifest():
    tools = ("read_file", "write_file", "edit_file", "glob", "grep", "shell", "ask_user",
             "view_image", "inspect_media", "show_media", "image_generate", "spawn_agent",
             "spawn_script", "session_search", "session_read")
    custom = [dict(name=f"scope_{key}", description="Fixture custom action; never run",
                   script=f"scripts/{key}.sh", call="json", timeout_seconds=15,
                   env={"SCOPE_FIXTURE_MODE": "synthetic"}, input={"type": "object", "properties": {
                       "query": {"type": "string"}}, "required": ["query"],
                       "additionalProperties": False}) for key in ("schedule", "log", "beacons")]
    platform = {key + "_developer_message": value for key, value in
                zip(("chat", "telegram", "web", "jobs"), (CHAT_PLATFORM, *NONCHAT))}
    return f"""\
name: {AGENT}
description: Synthetic observatory profile
max_turns: 200
platform_messages: {json.dumps(platform)}
session_history: true
spawn: {{max_parallel: 6, max_swarm_parallel: 50}}
tools:
  enabled: {json.dumps(tools)}
  custom: {json.dumps(custom)}
shell: {{auto_run: true, allow: ['*']}}
search: true
memory: {{insights_expansion: true, insights_max_tokens: 600}}
project_instructions: 'false'
"""


def install(fixture, root):
    env = fixture.env  # A complete replacement for the calling environment (execve).
    for key in ("XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        Path(env[key]).mkdir(mode=0o700)
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "PATH"):
        path = root / key.lower()
        path.mkdir(mode=0o700)
        env[key] = str(path)
    env.update(TERM_LLM_OFFLINE="1", TZ="UTC", XDG_CONFIG_DIRS=env["XDG_CONFIG_HOME"],
               XDG_DATA_DIRS=env["XDG_DATA_HOME"])
    peer = env.pop("OLLAMA_HOST")  # Use only the route in the synthetic config.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[key] = env[key.lower()] = peer
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"

    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    with (config / "config.yaml").open("a", encoding="utf-8") as out:
        out.write(f"chat:\n  instructions: {FALLBACK}\nskills:\n  enabled: false\n")
    bundle = config / "agents" / AGENT
    (bundle / "memory").mkdir(mode=0o700, parents=True)
    (bundle / "agent.yaml").write_text(manifest(), encoding="utf-8")
    (bundle / "system.md").write_text(SYSTEM, encoding="utf-8")
    for name, text in MEMORY.items():
        (bundle / "memory" / f"{name}.md").write_text(text, encoding="utf-8")


class Transcript(Screen):
    """Keep pre-alt-screen stderr as well as the visible interactive frame."""

    def __init__(self):
        super().__init__(ROWS, COLS)
        self.writes = []

    def feed(self, text):
        self.writes.append(text)
        super().feed(text)

    def visible_history(self):
        return _visible("".join(self.writes).encode())


def assert_requests(requests, home, start, end):
    first, second = requests
    systems = []
    for body, expected in zip((first, second), (
        [("user", QUESTIONS[0])],
        [("user", QUESTIONS[0]), ("assistant", REPLIES[0]), ("user", QUESTIONS[1])],
    )):
        assert body.get("model") == MODEL and body.get("stream") is True
        assert not body.get("tools"), "manifest granted tools without CLI opt-in"
        messages = [(msg["role"], msg["content"]) for msg in body["messages"]]
        assert messages[0][0] == "system" and messages[1:] == expected
        system = messages[0][1]
        systems.append(system)
        assert system.count(SYSTEM_INTRO) == system.count(CHAT_PLATFORM) == 1
        for text in MEMORY.values():
            assert system.count(text) == 1, "static memory missing, duplicated, or changed"
        for day in (start, end):
            weekday = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                       "Sunday")[day.weekday()]
            if f"Facts: {weekday} | {day.isoformat()} | UTC | ollama:{MODEL} | {home}" in system:
                break
        else:
            raise AssertionError("incorrect launch facts in provider context")
        for unwired in (*NONCHAT, FALLBACK, "{{file:", "scope_schedule", "SCOPE_FIXTURE_MODE"):
            assert unwired not in system, ("unexpected content in system context", unwired)
    assert systems[0] == systems[1], "launch grounding changed between turns"


def journey(binary, expect_settings_rejection):
    with tempfile.TemporaryDirectory(prefix="journey-") as temp:
        root = Path(temp)
        with OfflineChat(binary, root) as fixture:
            install(fixture, root)
            for reply in REPLIES:
                fixture.reply(reply)
            before = datetime.now(timezone.utc).date()
            tty = Terminal(fixture.binary, [str(fixture.binary), "chat", f"@{AGENT}"],
                           fixture.env, fixture.cwd, ROWS, COLS)
            tty.frame = transcript = Transcript()
            try:
                if expect_settings_rejection:
                    try:
                        tty.finish()
                    except AssertionError:
                        if tty.code != 1:
                            raise
                    assert tty.code == 1 and not fixture.requests
                    assert "unsupported requirement in agent settings" in transcript.visible_history()
                    return

                tty.expect_idle()
                assert not fixture.requests, "inference before the user entered text"
                for question, reply in zip(QUESTIONS, REPLIES):
                    tty.send(question.encode() + b"\r")
                    tty.expect(reply)
                    tty.expect_idle()
                tty.send(b"/quit\r")
                tty.finish()
                assert_requests(fixture.requests, fixture.home, before, datetime.now(timezone.utc).date())

                display = transcript.visible_history()
                startup = display.split(QUESTIONS[0], 1)[0]
                _, notice, labels = startup.partition(INACTIVE)
                assert notice, "inactive manifest capabilities not disclosed"
                for label in INACTIVE_LABELS:
                    assert label in labels.splitlines()[0], ("missing inactive feature label", label)
                assert "unsupported requirement in agent settings" not in display
                for private in (SYSTEM_INTRO, CHAT_PLATFORM, *MEMORY.values()):
                    assert private.splitlines()[0] not in display, "prompt content printed to terminal"
            finally:
                tty.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("binary", type=Path)
    cli.add_argument("--expect-settings-rejection", action="store_true")
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error("binary must be an absolute path")
    journey(args.binary, args.expect_settings_rejection)
    if args.expect_settings_rejection:
        print("OK: strict settings rejected the same installed-profile chat before inference")
    else:
        print("OK: named-profile chat completed two real PTY turns with rendered memory and platform context")
