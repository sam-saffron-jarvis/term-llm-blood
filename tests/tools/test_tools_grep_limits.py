#!/usr/bin/env python3
"""Grep must cap raw ripgrep output before presenting its grouped result."""

import json
import re

from ask_driver import Ask, tool


# Each file is below the native 256 KiB guard, but the 60 context groups
# together exceed Go's 8 MiB raw JSON capture limit.
body = ("x" * 1100 + "\n") * 80 + "wide_token\n" + ("y" * 1100 + "\n") * 80
fixtures = {f"wide/{i:02}.txt": body for i in range(60)}
fixtures["small/a.log"] = "token\n"
fixtures["small/b.log"] = "token\n"
cases = {
    "raw_cap": dict(pattern="wide_token", path="wide", context_lines=80, max_results=20000),
    "exact": dict(pattern="token", path="small", files_with_matches=True, max_results=2),
    "over": dict(pattern="token", path="small", files_with_matches=True, max_results=1),
}
with Ask(
    args=("--tools", "grep"),
    files=fixtures,
    turns=[
        [tool(id=name, name="grep", arguments=json.dumps(args), index=i)
         for i, (name, args) in enumerate(cases.items())],
        ["Done."],
    ],
    gap=0,
) as s:
    assert s.finish(timeout=20) == 0, (s.stdout, s.stderr)
    output = {m["tool_call_id"]: m["content"] for m in s.requests[1]["messages"] if m.get("role") == "tool"}
    captured = re.search(r"\n(\d+) matches in \1 files\n", output["raw_cap"])
    assert captured and 30 < int(captured[1]) < 60, output["raw_cap"][:512]
    assert set(output["exact"].splitlines()[1:]) == {"small/a.log", "small/b.log"}, output["exact"]
    over = output["over"].splitlines()[1:]
    assert len(over) == 2 and over[0] in {"small/a.log", "small/b.log"}, over
    assert over[1] == "[Results truncated at limit]", over

print("OK: grep bounds raw capture and distinguishes exact and exceeded filename limits")
