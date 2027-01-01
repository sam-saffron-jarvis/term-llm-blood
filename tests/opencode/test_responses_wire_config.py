"""Go YAML selects native Responses unless -p overrides the model."""

import sys

from opencode_fixture import OC, answer, resp


def check(binary):
    with OC(binary) as f:
        config = f.config.read_text(encoding="utf-8")
        f.config.write_text(
            config.replace("    model: deepseek-v4.1-flash\n", "    model: gpt-6-luna-high\n"),
            encoding="utf-8",
        )
        f.turns = [resp("configured reply"), answer("override reply")]
        ask = ("ask", "--text", "--no-spinner")
        configured_prompt = "Use the configured model."
        override_prompt = "Use the model override."

        r = f.run(*ask, configured_prompt)
        assert r.returncode == 0 and r.stdout.strip() == "configured reply", (r.stdout, r.stderr)
        r = f.run(*ask, "-p", "opencode-go:glm-5.4", override_prompt)
        assert r.returncode == 0 and r.stdout.strip() == "override reply", (r.stdout, r.stderr)

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/responses"),
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ], f.requests
        configured, override = (post["body"] for post in f.posts)
        assert configured["model"] == "gpt-6-luna", configured
        assert configured["reasoning"] == {"effort": "high", "summary": "auto"}, configured
        assert configured["store"] is False and configured["stream"] is True, configured
        assert [item for item in configured["input"] if item.get("role") == "user"] == [
            {"type": "message", "role": "user", "content": configured_prompt},
        ], configured
        assert "messages" not in configured and "reasoning_effort" not in configured, configured

        assert override["model"] == "glm-5.4" and override["stream"] is True, override
        assert [msg["content"] for msg in override["messages"] if msg["role"] == "user"] == [
            override_prompt,
        ], override
        assert {"input", "reasoning", "reasoning_effort"}.isdisjoint(override), override


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Go YAML selects OpenCode Go Responses; -p overrides it with Chat Completions")
