"""Keep the native opencode-go route and attribution across a read_file replay."""

import json
import sys

from opencode_fixture import OC, answer, call


def check(binary):
    filename = "notes.txt"
    payload = r'{"outer":{"text":"雪 café","literal":"\u2603 and \"quotes\""}}'
    prompt = f"Read {filename}; keep this literal JSON unchanged: {payload}"
    args = {"path": filename}
    call_id = "snapshot-read"
    final = "Snapshot replay complete."

    with OC(binary) as f:
        (f.root / filename).write_text(payload + "\n", encoding="utf-8")
        first_turn = call("read_file", args, ident=call_id)
        route = f.discovery["providers"][0]["routes"][0]

        class Turns(list):
            def pop(self, index=-1):
                turn = super().pop(index)
                if turn is first_turn:
                    # Change the live discovery document before the tool response
                    # triggers a second request. That request must use the snapshot.
                    f.discovery["revision"] += 1
                    route["local_prefix"] = "/fixture/changed/"
                return turn

        f.turns = Turns([first_turn, answer(final)])
        r = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:deepseek-v4.1-flash-max", prompt,
        )
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert r.stdout.strip() == final, r.stdout
        assert route["local_prefix"] == "/fixture/changed/"
        assert [(q["method"], q["path"]) for q in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
            ("POST", "/fixture/oc/chat/completions"),
        ]

        first, second = f.posts
        attribution = ("authorization", "x-opencode-client", "x-opencode-session")
        first_headers = tuple(first["headers"][key] for key in attribution)
        assert first_headers[:2] == (f"Bearer {f.token}", "term-llm")
        assert first_headers[2].strip(), first_headers
        assert tuple(second["headers"][key] for key in attribution) == first_headers

        for post in (first, second):
            assert [t["function"]["name"] for t in post["body"]["tools"]] == ["manage_workspace", "read_file"]
            assert [m["content"] for m in post["body"]["messages"] if m["role"] == "user"] == [prompt]

        assistant, result = second["body"]["messages"][-2:]
        assert assistant["role"] == "assistant", assistant
        assert assistant["reasoning_content"] == "", assistant
        tool_call, = assistant["tool_calls"]
        assert tool_call["id"] == call_id, tool_call
        assert tool_call["function"]["name"] == "read_file", tool_call
        assert json.loads(tool_call["function"]["arguments"]) == args, tool_call
        assert result["role"] == "tool" and result["tool_call_id"] == call_id, result
        assert payload in result["content"], result


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: opencode-go preserves discovery and attribution across read_file replay")
