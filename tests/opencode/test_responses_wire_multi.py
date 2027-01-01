#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_multi.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, finished, rcall, resp


READS = [
    (f"call_{i}", {"path": f"file-{i}.txt", "start_line": 1, "end_line": 1},
     f"Fixture line {i}")
    for i in range(1, 7)
]
ROUNDS = [READS[0:2], READS[2:4], READS[4:6]]
PROMPT = "Read the six fixture files, two per round."
FINAL = "Finished all three rounds of reads."

def turn(pairs):
    output = []
    for ident, args, _ in pairs:
        (event,) = rcall("read_file", args, ident=ident)
        output.extend(event["response"]["output"])
    return [finished(output)]


def check_call(item, ident, args):
    assert set(item) == {"type", "call_id", "name", "arguments"}, item
    assert item["type"] == "function_call" and item["call_id"] == ident, item
    assert item["name"] == "read_file" and json.loads(item["arguments"]) == args, item

def check(binary):
    with OC(binary) as f:
        for _, args, line in READS:
            (f.root / args["path"]).write_text(line + "\n", encoding="utf-8")
        f.turns = [turn(round_) for round_ in ROUNDS] + [resp(FINAL)]
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:gpt-6-luna-low", PROMPT,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == FINAL + "\n\n", result.stdout
        assert [post["path"] for post in f.posts] == ["/fixture/oc/responses"] * 4, f.requests

        base = f.posts[0]["body"]["input"]
        assert base and all(item.get("type") == "message" for item in base), base
        assert base[-1] == {"type": "message", "role": "user", "content": PROMPT}, base
        for index, post in enumerate(f.posts):
            items = post["body"]["input"]
            assert items[:len(base)] == base, (index, items)
            for item in items:
                assert not any("reasoning" in key for key in item), (index, item)
            tail = items[len(base):]
            assert len(tail) == 4 * index, (index, tail)
            for round_index in range(index):
                block = tail[4 * round_index:4 * round_index + 4]
                pairs = ROUNDS[round_index]
                for slot, (ident, args, _) in enumerate(pairs):
                    check_call(block[slot], ident, args)
                expected_results = [
                    {"type": "function_call_output", "call_id": ident, "output": "1: " + line}
                    for ident, _, line in pairs
                ]
                assert sorted(block[2:], key=lambda item: item["call_id"]) == sorted(
                    expected_results, key=lambda item: item["call_id"]
                ), (index, round_index, block)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: three Responses read_file rounds replay chronologically without reasoning fields")
