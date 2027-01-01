"""Standalone direct OpenCode Go ask with an allowed local tool replay.

Run: python3 -B tests/opencode/test_direct_journey.py /absolute/path/to/term-llm
"""

import json
from pathlib import Path
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, call


MODEL = "Future-Fixture-44-Max"
BASE_ID = "Future-Fixture-44"
PROMPT = "Read the second line of the synthetic fixture."
FINAL = "Direct chat read complete."
CALL_ID = "read-1"
REASONING = "Synthetic private reasoning: inspect only the requested line."


def journey(binary):
    # OC physically copies just the executable into a private empty bin/ and
    # snapshots all requests to a disposable loopback server. No SDK is copied.
    with OC(binary) as f:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.config.write_text(
            "default_provider: opencode-go\n"
            "providers:\n"
            "  opencode-go:\n"
            "    type: opencode-go\n"
            f"    model: {MODEL}\n"
            f'    base_url: "{f.url}/v1"\n'
            f'    api_key: "{f.token}"\n',
            encoding="utf-8",
        )
        f.catalog = {"data": [{"id": BASE_ID}, {"id": MODEL}]}
        # A direct custom base must not consult the optional public metadata;
        # make any such attempt observable in the local fixture instead.
        f.env["OPENCODE_CATALOG_BASE_URL"] = f.url
        f.metadata = {"opencode-go": {"models": {
            MODEL: {"provider": {"npm": "@ai-sdk/openai"}},
        }}}

        args = {"path": "notes.txt", "start_line": 2, "end_line": 2}
        token = f"actual local fixture content {uuid4().hex} 雪"
        original = f"not requested\n{token}\nnot requested either\n"
        note = f.root / args["path"]
        note.write_text(original, encoding="utf-8")
        first_turn = call("read_file", args, ident=CALL_ID, reasoning=REASONING)

        class Turns(list):
            def pop(self, index=-1):
                turn = super().pop(index)
                if turn is first_turn:
                    # A follow-up must keep the exact target already resolved
                    # for this ask, even if the live list now changes.
                    f.catalog = {"data": [{"id": BASE_ID}]}
                return turn

        f.turns = Turns([first_turn, answer(FINAL)])
        observed = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", f"opencode-go:{MODEL}", PROMPT,
        )
        assert observed.returncode == 0, (observed.returncode, observed.stdout, observed.stderr)
        assert observed.stdout == FINAL + "\n\n", observed.stdout
        assert not f.turns
        assert all(marker not in observed.stdout + observed.stderr
                   for marker in (f.token, REASONING))
        assert [(r["method"], r["path"]) for r in f.requests] == [
            ("GET", "/v1/models"),
            ("POST", "/v1/chat/completions"),
            ("POST", "/v1/chat/completions"),
        ], [(r["method"], r["path"]) for r in f.requests]

        for request in f.requests:
            assert request["headers"].get("authorization") == f"Bearer {f.token}"
            assert request["headers"].get("x-opencode-client") == "term-llm"
        first, second = f.posts
        session = first["headers"].get("x-opencode-session", "")
        assert session.strip() and second["headers"].get("x-opencode-session") == session
        for post in f.posts:
            body = post["body"]
            assert body["model"] == MODEL, body
            assert not body.get("reasoning_effort"), body  # -Max is a literal, live ID.
            assert body["stream"] is True, body
            assert [tool["function"]["name"] for tool in body["tools"]] == ["manage_workspace", "read_file"]
            assert [m["content"] for m in body["messages"] if m["role"] == "user"] == [PROMPT]
        assert token not in json.dumps(first["body"], ensure_ascii=False)

        assistant, result = second["body"]["messages"][-2:]
        assert assistant["role"] == "assistant"
        assert assistant["reasoning_content"] == REASONING
        assert REASONING not in (assistant.get("content") or "")
        (tool_call,) = assistant["tool_calls"]
        assert tool_call["id"] == CALL_ID and tool_call["type"] == "function"
        assert tool_call["function"]["name"] == "read_file"
        assert json.loads(tool_call["function"]["arguments"]) == args
        assert result["role"] == "tool" and result["tool_call_id"] == CALL_ID
        assert result["content"] == "2: " + token, result
        assert note.read_text(encoding="utf-8") == original
        assert list(f.binary.parent.iterdir()) == [f.binary]

        # The identical selector on a fresh command now misses the literal
        # suffix ID and takes Go's unknown-model suffix split. This distinguishes
        # actually using the bound list from sending an unused GET before POST.
        request_count = len(f.requests)
        next_final = "Direct chat after availability changed."
        f.turns.append(answer(next_final))
        observed = f.run("ask", "--porcelain", "--no-spinner", "-p", f"opencode-go:{MODEL}", PROMPT)
        assert observed.returncode == 0, (observed.returncode, observed.stdout, observed.stderr)
        assert observed.stdout == next_final + "\n\n", observed.stdout
        requests = [(r["method"], r["path"]) for r in f.requests[request_count:]]
        assert requests == [("GET", "/v1/models"), ("POST", "/v1/chat/completions")], requests
        body = f.posts[-1]["body"]
        assert body["model"] == BASE_ID and body.get("reasoning_effort") == "Max", body
        assert not f.turns and list(f.binary.parent.iterdir()) == [f.binary]

    print("PASS: standalone bound live selection and actual read_file replay")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    journey(Path(sys.argv[1]))
