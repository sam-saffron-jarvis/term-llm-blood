#!/usr/bin/env python3
"""Run with python3 -B tests/tools/test_tools_diff.py ./term-llm."""

from chat_driver import Chat


FILE = "diff-target.txt"
BEFORE = "alpha\nbeta\ngamma\n"
AFTER = "alpha\nBETA\ngamma\n"

APPLY_DIFF = f"""--- {FILE}
+++ {FILE}
@@ -1,3 +1,3 @@
 alpha
-beta
+BETA
 gamma"""

# Context line "missing-context" is not in the file, so this hunk cannot apply.
MISMATCH_DIFF = f"""--- {FILE}
+++ {FILE}
@@ -1,3 +1,4 @@
 alpha
 BETA
 missing-context
+SHOULD-NOT-APPLY"""


with Chat(args=("--tools", "unified_diff"), turns=[
    {"calls": [("c1", "unified_diff", {"diff": APPLY_DIFF})]},
    {"calls": [("c2", "unified_diff", {"diff": MISMATCH_DIFF})]},
    ["Final OK"],
]) as s:
    target = s.root / FILE
    target.write_text(BEFORE, encoding="utf-8")
    s.send("Apply a small test diff\r")

    # A harmless hunk in the cwd waits for explicit approval before mutating.
    s.expect("Allow unified_diff?")
    s.expect("y/n")
    assert len(s.requests) == 1, s.requests
    assert target.read_text(encoding="utf-8") == BEFORE, target.read_text(encoding="utf-8")
    s.send("y")

    # The approved hunk applies; the next call has mismatched context and must
    # not change the file even though it is approved as well.
    s.expect("Allow unified_diff?")
    s.expect("y/n")
    assert len(s.requests) == 2, s.requests
    assert target.read_text(encoding="utf-8") == AFTER, target.read_text(encoding="utf-8")
    s.send("y")

    s.expect("Final OK")
    assert len(s.requests) == 3, s.requests
    assert target.read_text(encoding="utf-8") == AFTER, target.read_text(encoding="utf-8")
    s.expect_idle(timeout=6)
    assert s.quit() == 0, s.text
    assert target.read_text(encoding="utf-8") == AFTER, target.read_text(encoding="utf-8")

print("OK: unified_diff applies an approved in-cwd hunk and mismatched context does not mutate")
