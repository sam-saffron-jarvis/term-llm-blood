#!/usr/bin/env python3
"""Check native Gemini preserves escaped CLI system and user prompts."""

import sys

from opencode_fixture import OC, gem


def check(binary):
    system = 'Policy 雪 🧭: say "hello".\nKeep the quotes.'
    prompt = 'Read {"message":"café 🚀 \\"hello\\"","unicode":"\\u96ea"}\nThen reply.'
    with OC(binary) as f:
        f.turns = [gem("ok")]
        result = f.run(
            "ask", "--text", "--no-spinner", "-m", system,
            "-p", "opencode-go:gemini-4-argon", prompt,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout.strip() == "ok", (result.stdout, result.stderr)
        assert [post["path"] for post in f.posts] == [
            "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse",
        ], f.requests
        body = f.posts[0]["body"]
        assert body["systemInstruction"] == {"role": "user", "parts": [{"text": system}]}, body
        assert body["contents"] == [{"role": "user", "parts": [{"text": prompt}]}], body
        gemini_fields = {"systemInstruction", "contents", "generationConfig", "tools", "toolConfig"}
        assert body.keys() <= gemini_fields, body


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: Gemini preserves escaped system and user prompt text")
