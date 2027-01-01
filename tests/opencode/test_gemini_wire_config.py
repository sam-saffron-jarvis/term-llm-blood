"""OpenCode Go selects native Gemini from YAML and honors a GLM CLI override."""

import sys

from opencode_fixture import OC, answer, gem


def check(binary):
    with OC(binary) as f:
        config = f.config.read_text(encoding="utf-8")
        default = "    model: deepseek-v4.1-flash\n"
        assert default in config, config
        f.config.write_text(
            config.replace(default, "    model: gemini-4-argon-medium\n"),
            encoding="utf-8",
        )
        f.turns = [gem("configured reply"), answer("override reply")]
        ask = ("ask", "--text", "--no-spinner")
        configured_prompt = "Use the configured model."
        override_prompt = "Use the model override."

        r = f.run(*ask, configured_prompt)
        assert r.returncode == 0 and r.stdout.strip() == "configured reply", (r.stdout, r.stderr)
        r = f.run(*ask, "-p", "opencode-go:glm-5.4", override_prompt)
        assert r.returncode == 0 and r.stdout.strip() == "override reply", (r.stdout, r.stderr)

        assert [(req["method"], req["path"]) for req in f.requests] == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"),
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ], f.requests
        configured, override = (post["body"] for post in f.posts)
        assert configured["contents"] == [
            {"role": "user", "parts": [{"text": configured_prompt}]},
        ], configured
        assert configured["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}, configured
        assert {"contents", "systemInstruction", "generationConfig"}.issuperset(configured), configured

        assert override["model"] == "glm-5.4" and override["stream"] is True, override
        assert [msg["content"] for msg in override["messages"] if msg["role"] == "user"] == [
            override_prompt,
        ], override
        assert {
            "contents", "systemInstruction", "generationConfig", "toolConfig", "reasoning_effort",
        }.isdisjoint(override), override


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: YAML selects native Gemini; -p switches to native GLM without inheriting effort")
