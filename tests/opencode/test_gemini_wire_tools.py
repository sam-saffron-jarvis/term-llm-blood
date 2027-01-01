#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_tools.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gcall, gem


def check(binary):
    args = {"path": "x.txt", "start_line": 1, "end_line": 1}
    call_id = "call_read"
    line = "local fixture content"
    final = "Finished reading."
    with OC(binary) as f:
        (f.root / args["path"]).write_text(line + "\nnot requested\n", encoding="utf-8")
        f.turns = [gcall("read_file", args, call_id), gem(final)]
        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:gemini-4-argon-low", "Read line 1 of x.txt.")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert len(f.posts) == 2, f.requests
        for post in f.posts:
            body = post["body"]
            workspace, read = body["tools"]
            # Both tools are portable functions, not Google Search.
            assert set(workspace) == set(read) == {"functionDeclarations"}, body["tools"]
            assert not {"search", "googleSearch", "google_search"} & body.keys(), body
            (workspace_declaration,) = workspace["functionDeclarations"]
            (declaration,) = read["functionDeclarations"]
            assert [workspace_declaration["name"], declaration["name"]] == ["manage_workspace", "read_file"]
            schema = declaration["parameters"]
            assert schema["type"] == "OBJECT", schema
            assert schema["properties"]["path"]["type"] == "STRING", schema
            assert "path" in schema["required"], schema
            for field in ("start_line", "end_line"):
                assert schema["properties"][field]["type"] == "INTEGER", schema
            assert body["toolConfig"] == {"functionCallingConfig": {"mode": "AUTO"}}, body
            assert body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "LOW", body

        replay = [(message["role"], part) for message in f.posts[1]["body"]["contents"]
                  for part in message["parts"] if {"functionCall", "functionResponse"} & part.keys()]
        assert replay == [
            ("model", {"functionCall": {"id": call_id, "name": "read_file", "args": args}}),
            ("user", {"functionResponse": {"id": call_id, "name": "read_file",
                                           "response": {"output": "1: " + line}}}),
        ], replay


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native opencode-go Gemini keeps AUTO and LOW with read_file and replays its result")
