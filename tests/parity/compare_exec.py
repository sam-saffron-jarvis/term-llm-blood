#!/usr/bin/env python3
"""Compare installed Go and native Blood exec, without running suggestions.

    python3 -B tests/parity/compare_exec.py ./term-llm
    python3 -B tests/parity/compare_exec.py --go-only  # exercise the real control alone

The shared contract is print-only auto-pick over synthetic OpenAI-compatible
HTTP. Go uses an Ollama-named openai_compatible provider to exercise SSE; Blood
uses non-streaming JSON. This is not a test of live Ollama, TTY/approval,
execution, search, auxiliary tools, or Go's clipboard/glob support.
"""

import argparse
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading


MODEL = "synthetic-exec:fixture"
TOOL = "suggest_commands"
ENDPOINT = "/v1/chat/completions"
REQUEST = "list files by size"
CONFIG_INSTRUCTIONS = "Prefer the synthetic config convention."
CLI_INSTRUCTIONS = "Prefer the synthetic command-line convention."
FILENAME = "inventory.txt"
FILE_TEXT = "sample-file size=17"
STDIN_TEXT = "sample-stdin size=82"
COMMAND = "printf '%s\\n' 'synthetic highest-ranked command'"
SUGGESTIONS = [
    {"command": "printf '%s\\n' 'synthetic first command'", "explanation": "First, not best.", "likelihood": 3},
    {"command": COMMAND, "explanation": "Highest likelihood.", "likelihood": 10},
    {"command": "printf '%s\\n' 'synthetic last command'", "explanation": "Last, not best.", "likelihood": 6},
]


def response(stream, count):
    arguments = json.dumps({"suggestions": SUGGESTIONS[:count]})
    common = {"id": "fixture-completion", "model": MODEL}
    call = {"id": "fixture-tool", "type": "function", "function": {"name": TOOL}}
    if not stream:
        call["function"]["arguments"] = arguments
        envelope = dict(common, object="chat.completion", choices=[{
            "index": 0, "finish_reason": "tool_calls",
            "message": {"role": "assistant", "content": None, "tool_calls": [call]},
        }])
        return "application/json", json.dumps(envelope).encode()

    middle = len(arguments) // 2
    call["function"]["arguments"] = arguments[:middle]
    deltas = [
        ({"role": "assistant", "tool_calls": [dict(call, index=0)]}, None),
        ({"tool_calls": [{"index": 0, "function": {"arguments": arguments[middle:]}}]}, None),
        ({}, "tool_calls"),
    ]
    events = [dict(common, object="chat.completion.chunk", choices=[{
        "index": 0, "delta": delta, "finish_reason": finish,
    }]) for delta, finish in deltas]
    return "text/event-stream", ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
                                 + "data: [DONE]\n\n").encode()


def suggestion_tool(body):
    tool, = (tool for tool in body["tools"] if tool["function"]["name"] == TOOL)
    return tool


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != ENDPOINT:
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                raise ValueError("unexpected request size")
            body = json.loads(self.rfile.read(length))
            schema = suggestion_tool(body)["function"]["parameters"]
            count = schema["properties"]["suggestions"]["minItems"]
            if count not in (2, 3):
                raise ValueError("unexpected suggestion count")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.send_error(400, str(exc))
            return
        self.server.requests.append(body)
        content_type, payload = response(body.get("stream") is True, count)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def run_client(binary, go, root, cwd, origin, contextual):
    # Never inherit provider/TLS/credential settings. The stub rejects proxy
    # requests (including CONNECT), so proxy-aware traffic cannot escape it.
    env = {
        "PATH": "/usr/bin:/bin", "SHELL": "/bin/sh", "LC_ALL": "C",
        "TERM": "dumb", "NO_COLOR": "1", "HTTP_PROXY": origin, "HTTPS_PROXY": origin,
        "NO_PROXY": "127.0.0.1", "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                 "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS", "TMPDIR"):
        directory = root / name.lower()
        directory.mkdir(mode=0o700, parents=True)
        env[name] = str(directory)
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
    config.parent.mkdir()
    config.write_text(
        "default_provider: ollama\nproviders:\n  ollama:\n"
        f"    type: openai_compatible\n    base_url: {origin}/v1\n    model: {MODEL}\n"
        f"exec:\n  suggestions: 3\n  instructions: {CONFIG_INSTRUCTIONS}\n",
        encoding="utf-8",
    )
    args = [str(binary), "exec", "--print-only", "--auto-pick"]
    if go:
        args += ["--no-search", "--no-web-fetch", "--skills", "none"]
    if contextual:
        args += ["-n", "2", "-m", CLI_INSTRUCTIONS, "-f", FILENAME]
    result = subprocess.run(args + [REQUEST], cwd=cwd, env=env, capture_output=True,
                            text=True, input=STDIN_TEXT if contextual else "", timeout=15)
    assert result.returncode == 0, (binary, result.returncode, result.stderr, result.stdout)
    assert result.stdout == COMMAND + "\n", (binary, result.stdout, result.stderr)


def semantics(body, go, cwd, contextual):
    assert body["model"] == MODEL, body
    assert (body.get("stream") is True) == go, body
    system, user = body["messages"]
    assert [system["role"], user["role"]] == ["system", "user"], body
    count = 2 if contextual else 3
    instructions = CLI_INSTRUCTIONS if contextual else CONFIG_INSTRUCTIONS
    system_text = system["content"].replace("- Shell: /bin/sh", "- Shell: sh")
    for fragment in (f"suggest exactly {count} shell commands", "- Operating System: linux",
                     "- Architecture: amd64", "- Shell: sh", f"- Current Directory: {cwd}",
                     f"- User Context: {instructions}", "MUST call the suggest_commands tool"):
        assert fragment in system_text, (fragment, system_text)
    assert "You have access to web search" not in system_text, system_text
    if contextual:
        assert CONFIG_INSTRUCTIONS not in system_text, system_text
    expected_user = f"I want to: {REQUEST}"
    if contextual:
        expected_user = (f"<<<<< FILE: {FILENAME} >>>>>\n{FILE_TEXT}\n<<<<< END FILE >>>>>\n"
                         f"<<<<< STDIN >>>>>\n{STDIN_TEXT}\n<<<<< END STDIN >>>>>\n\n" + expected_user)
    assert user["content"] == expected_user, user
    tool = suggestion_tool(body)
    assert tool["type"] == "function", tool
    if not go:
        assert body["tools"] == [tool], body["tools"]
    choice = body["tool_choice"]
    assert choice == {"type": "function", "function": {"name": TOOL}}, choice
    schema = tool["function"]["parameters"]
    array = schema["properties"]["suggestions"]
    assert schema["type"] == "object" and schema["required"] == ["suggestions"], schema
    assert array["type"] == "array" and array["minItems"] == array["maxItems"] == count, array
    item = array["items"]
    types = {name: spec["type"] for name, spec in item["properties"].items()}
    assert item["type"] == "object" and set(item["required"]) == set(types), item
    assert types == {"command": "string", "explanation": "string", "likelihood": "integer"}, item
    return " ".join(system_text.split()), user["content"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blood", nargs="?", type=Path)
    parser.add_argument("--go-bin", type=Path, default=Path("/usr/local/bin/term-llm"))
    parser.add_argument("--go-only", action="store_true")
    args = parser.parse_args()
    if args.go_only == (args.blood is not None):
        parser.error("supply either the native Blood executable or --go-only")
    go = args.go_bin.resolve()
    blood = args.blood.resolve() if args.blood else None
    for binary in (go, blood) if blood else (go,):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error(f"not an executable: {binary}")
    if blood and blood.samefile(go):
        parser.error("the native Blood target and Go control must be different executables")

    with (tempfile.TemporaryDirectory(prefix="compare-exec-") as temp,
          http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server):
        server.requests = []
        origin = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for scenario, contextual in (("config defaults", False), ("flags, file, and stdin", True)):
                root = Path(temp) / str(int(contextual))
                cwd = root / "work"
                cwd.mkdir(parents=True)
                (cwd / FILENAME).write_text(FILE_TEXT, encoding="utf-8")
                prompts = []
                for label, binary in (("Go", go), ("Blood", blood)):
                    if binary is None:
                        continue
                    start = len(server.requests)
                    run_client(binary, label == "Go", root / label, cwd, origin, contextual)
                    captured = server.requests[start:]
                    assert len(captured) == 1, (label, scenario, captured)
                    prompts.append(semantics(captured[0], label == "Go", cwd, contextual))
                if blood:
                    assert prompts[0] == prompts[1], (scenario, prompts)
                print(f"PASS ({'Go/Blood' if blood else 'Go control only'}): {scenario}")
        finally:
            server.shutdown()
            thread.join()
    print("Not compared: live providers, wire framing, TTY/approval, execution, search/tools, clipboard/globs.")


if __name__ == "__main__":
    main()
