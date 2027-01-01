"""Native opencode-go exec prints a streamed suggestion without running it."""

import sys

from opencode_fixture import OC, call


TOOL = "suggest_commands"
PROMPT = 'Create the "print only" fixture marker'
MARKER = "a12-exec-marker.txt"
COMMAND = f"touch {MARKER}"


def main():
    with OC(sys.argv[1]) as f:
        f.turns.append(call(TOOL, {"suggestions": [{
            "command": COMMAND,
            "explanation": "Create a marker in the fixture working directory.",
            "likelihood": 10,
        }]}))
        r = f.run(
            "exec", "--print-only", "-n", "1", "-p",
            "opencode-go:deepseek-v4.1-flash-max", PROMPT,
        )
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert r.stdout == COMMAND + "\n", r.stdout
        assert not (f.root / MARKER).exists(), "--print-only executed the suggestion"

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ]
        post, = f.posts
        assert post["headers"]["authorization"] == f"Bearer {f.token}"
        assert post["headers"]["x-opencode-client"] == "term-llm"
        body = post["body"]
        assert body["model"] == "deepseek-v4.1-flash"
        assert body["reasoning_effort"] == "max"
        assert body["stream"] is True
        assert body["stream_options"]["include_usage"] is True
        assert body["messages"][-1]["role"] == "user"
        assert body["messages"][-1]["content"] == f"I want to: {PROMPT}"
        assert body["tool_choice"] == {"type": "function", "function": {"name": TOOL}}

        tool, = body["tools"]
        assert tool["type"] == "function" and tool["function"]["name"] == TOOL
        schema = tool["function"]["parameters"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert schema["required"] == ["suggestions"]
        assert set(schema["properties"]) == {"suggestions"}
        array = schema["properties"]["suggestions"]
        assert array["type"] == "array" and array["minItems"] == array["maxItems"] == 1
        item = array["items"]
        assert item["type"] == "object" and item["additionalProperties"] is False
        fields = {"command": "string", "explanation": "string", "likelihood": "integer"}
        assert set(item["required"]) == set(fields)
        assert {key: spec["type"] for key, spec in item["properties"].items()} == fields

    print("OK: opencode-go exec prints one suggestion without executing it")


if __name__ == "__main__":
    main()
