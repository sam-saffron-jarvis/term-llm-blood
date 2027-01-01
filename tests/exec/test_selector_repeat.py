#!/usr/bin/env python3
"""Run with: python3 -B tests/exec/test_selector_repeat.py ./term-llm."""

from selector_driver import ITEMS, Session


INSTRUCTION = 'Prefer the local "POSIX" utilities.'
REFINEMENTS = ("just the total", "keep it portable")
SECOND_TOP = ": middle round"
FINAL_PICK = ": final round second choice"
DOWN = b"\x1b[B"

rounds = [
    ITEMS,
    [{**ITEMS[0], "command": SECOND_TOP}, *ITEMS[1:]],
    [ITEMS[0], {**ITEMS[1], "command": FINAL_PICK}, ITEMS[2]],
]

with Session(
    args=["--print-only", "-f", "orders.txt", "-m", INSTRUCTION],
    rounds=rounds,
    stdout_pipe=True,
) as s:
    content = (s.root / "orders.txt").read_text(encoding="utf-8")
    if not content.endswith("\n"):
        content += "\n"
    context = f"<<<<< FILE: orders.txt >>>>>\n{content}<<<<< END FILE >>>>>\n\n"

    s.expect("something else...")
    for refinement, next_command in zip(REFINEMENTS, (SECOND_TOP, FINAL_PICK)):
        for _ in ITEMS:
            s.send(DOWN)
        s.expect("What else should I know?")
        s.send(refinement)
        s.expect(refinement)
        s.send(b"\r")
        s.expect(next_command)
        s.expect("something else...")

    s.send(DOWN)
    s.expect(f"> {FINAL_PICK}")
    s.send(b"\r")
    assert s.finish() == 0, s.text
    assert s.stdout == f"{FINAL_PICK}\n".encode(), s.stdout

    assert len(s.requests) == 3, s.requests
    prompt = "count lines"
    for index, request in enumerate(s.requests):
        system, user = request["messages"]
        assert (system["role"], user["role"]) == ("system", "user"), request
        assert f"- User Context: {INSTRUCTION}\n" in system["content"], system
        assert user["content"] == f"{context}I want to: {prompt}", user
        if index < len(REFINEMENTS):
            prompt += f" ({REFINEMENTS[index]})"

print("OK: repeated refinements preserve exec context and select the final result")
