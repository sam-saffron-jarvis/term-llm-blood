"""Native OpenCode Go Messages honors YAML model fallback and CLI overrides."""

import sys

from opencode_fixture import OC, msg


def check(binary):
    with OC(binary) as f:
        config = f.config.read_text(encoding="utf-8")
        default = "    model: deepseek-v4.1-flash\n"
        assert default in config, config
        f.config.write_text(
            config.replace(default, "    model: qwen3.8-flash-medium\n"),
            encoding="utf-8",
        )
        cases = [
            ((), "qwen3.8-flash", "medium", "configured reply"),
            (("-p", "opencode-go:minimax-m3"), "minimax-m3", None, "override reply"),
            (("-p", "opencode-go:qwen3.8-flash-medium"), "qwen3.8-flash", "medium", "switch back reply"),
        ]
        f.turns = [msg(reply) for _, _, _, reply in cases]
        for index, (selector, model, effort, reply) in enumerate(cases, 1):
            r = f.run("ask", "--text", "--no-spinner", *selector, "hello")
            assert r.returncode == 0 and r.stdout.strip() == reply, (r.stdout, r.stderr)
            assert len(f.posts) == index, f.posts
            post = f.posts[-1]
            assert post["path"] == "/fixture/oc/messages/v1/messages", post
            body = post["body"]
            assert body["model"] == model, body
            assert "reasoning_effort" not in body, body
            if effort is None:
                assert "output_config" not in body, body
            else:
                assert body["output_config"] == {"effort": effort}, body


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: YAML model fallback, CLI override, and explicit switch back use native Messages")
