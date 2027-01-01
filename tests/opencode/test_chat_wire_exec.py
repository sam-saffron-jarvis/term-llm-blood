"""Native OpenCode Go step-5 exec prints a streamed suggestion without running it."""

import sys

from opencode_fixture import OC, call


TOOL = "suggest_commands"
PROMPT = "Write a fixture marker with printf"
MARKER = "a13-exec-marker.txt"
COMMAND = f"printf '%s\\n' a13-exec-marker > {MARKER}"


def main():
    with OC(sys.argv[1]) as f:
        f.turns.append(call(TOOL, {"suggestions": [{
            "command": COMMAND,
            "explanation": "Write a marker in the fixture working directory.",
            "likelihood": 10,
        }]}))
        r = f.run(
            "exec", "--print-only", "-n", "1", "-p",
            "opencode-go:step-5-xhigh", PROMPT,
        )
        assert r.returncode == 0, (r.stdout, r.stderr)
        assert r.stdout == COMMAND + "\n", r.stdout
        assert not (f.root / MARKER).exists(), "--print-only executed the suggestion"

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ]
        post, = f.posts
        body = post["body"]
        assert body["model"] == "step-5", body
        assert body["reasoning_effort"] == "xhigh", body
        assert body["stream"] is True, body
        assert body["tool_choice"] == {"type": "function", "function": {"name": TOOL}}, body

    print("OK: OpenCode Go step-5 exec prints one suggestion without executing it")


if __name__ == "__main__":
    main()
