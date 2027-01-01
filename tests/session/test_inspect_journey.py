#!/usr/bin/env python3
"""A42/g08: recover completed and unfinished tool conversations with either CLI."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from session_inspect_fixture import DIALOGUE, IDS, NAMES, seed


DIALOGUE_HEADING = re.compile(r"^#{2,3} (?:User|Assistant)\n\n", re.M)
TOOL_DETAILS = re.compile(r"^<details>\n.*?^</details>\n", re.M | re.S)


def markdown_dialogue(markdown):
    # Both formats have dialogue headings. Go also wraps tool activity in
    # details blocks, and uses horizontal rules between turns.
    blocks = DIALOGUE_HEADING.split(markdown)[1:]
    dialogue = []
    for block in blocks:
        text = TOOL_DETAILS.sub("", block).strip("\n")
        if text == "---":
            text = ""
        elif text.endswith("\n\n---"):
            text = text.removesuffix("\n\n---").strip("\n")
        if text:
            dialogue.append(text)
    return tuple(dialogue)


def journey(exe):
    with tempfile.TemporaryDirectory(prefix="a42-sessions-") as tmp:
        root = Path(tmp).resolve()
        cwd = root / "workspace"
        cwd.mkdir()
        env = {
            "PATH": os.defpath,
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        }
        for key, name in {
            "HOME": "home",
            "XDG_CONFIG_HOME": "config",
            "XDG_CACHE_HOME": "cache",
            "XDG_DATA_HOME": "data",
            "XDG_STATE_HOME": "state",
            "XDG_RUNTIME_DIR": "runtime",
            "TMPDIR": "tmp",
        }.items():
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        config = root / "config" / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.write_text("{}\n", encoding="utf-8")
        config.chmod(0o600)
        env["TERM_LLM_CONFIG"] = str(config)
        db = seed(root)

        def sessions(*args):
            result = subprocess.run(
                [str(exe), "sessions", "--session-db", str(db), *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=15,
            )
            assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
            return result.stdout

        listing = sessions("list")
        for number in (1, 2, 3):
            title = re.escape(NAMES[number])
            assert re.search(rf"^[ \t]*#?{number}[ \t]+[^\n]*\b{title}\b", listing, re.M), (
                f"missing #{number} {NAMES[number]}", listing,
            )

        for number in (1, 2, 3):
            selector = f"#{number}"
            detail = json.loads(sessions("show", "--json", selector))
            meta = detail["session"]
            assert (meta["number"], meta["id"]) == (number, IDS[number]), meta
            # Compare dialogue in returned order, without sorting or inspecting
            # raw parts. Exact equality catches a fabricated pending reply.
            dialogue = tuple(
                row["text_content"] for row in detail["messages"]
                if row["role"] in ("user", "assistant") and row["text_content"]
            )
            assert dialogue == DIALOGUE[number], (selector, dialogue, DIALOGUE[number])

            output = cwd / f"session-{number}.md"
            sessions("export", selector, str(output))
            assert output.is_file(), (selector, "missing Markdown export")
            exported = markdown_dialogue(output.read_text(encoding="utf-8"))
            assert exported == DIALOGUE[number], (selector, exported, DIALOGUE[number])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_inspect_journey.py /absolute/executable")
    journey(Path(sys.argv[1]))
    print("OK: recovered both tool conversations and exported their authored dialogue")
