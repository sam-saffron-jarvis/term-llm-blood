#!/usr/bin/env python3
"""Advertise the full pinned Go media definitions in ask and chat."""

import json
from pathlib import Path

from ask_driver import Ask
from chat_driver import Chat


NAMES = {"show_media", "inspect_media", "image_generate", "view_image"}
SELECTION = ",".join(sorted(NAMES))
FINAL = "Final OK"


def check(requests):
    fixtures = Path(__file__).resolve().parents[1] / "testdata" / "tool_schemas"
    expected = {}
    for fixture in ("all.json", "inspect_media.json"):
        for entry in json.loads((fixtures / fixture).read_text()):
            name = entry["function"]["name"]
            # Go's registry automatically adds this for path-capable tools.
            if name in NAMES or name == "manage_workspace":
                expected[name] = entry
    assert len(requests) == 1, requests
    actual = {entry["function"]["name"]: entry for entry in requests[0]["tools"]}
    assert actual == expected, (actual, expected)


def main():
    with Ask(args=["--tools", SELECTION], turns=[[FINAL]], question="hello") as run:
        assert run.finish() == 0, run.stderr
        check(run.requests)
    with Chat(args=("--tools", SELECTION, "--no-search"), turns=[[FINAL]]) as run:
        run.send("hello\r")
        run.expect(FINAL, timeout=6)
        check(run.requests)
        assert run.quit() == 0, run.text[-900:]


if __name__ == "__main__":
    main()
