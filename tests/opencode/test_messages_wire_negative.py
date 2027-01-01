#!/usr/bin/env python3
"""A15 Messages near-misses fall back to the absent SDK without sending HTTP."""

from pathlib import Path
import sys

from opencode_fixture import OC, msg


def ask(f, selected):
    return f.run("ask", "--text", "--no-spinner", "-p", f"opencode-go:{selected}", "hello")


def main(binary):
    with OC(binary) as f:
        assert not (f.binary.parent / "term-llm-provider-sdk").exists()
        for selected in (
            "Qwen4-max-low",       # Model ID case is significant.
            "qwen4-max-LOW",       # Effort case is significant too.
            "qwen4-max-low-high",  # Only one effort suffix is allowed.
            "qwen4-max-medium",    # Known effort, not allowed for this model.
            "qwen3.7-plus-low",    # The budget fallback only admits high/max.
        ):
            r = ask(f, selected)
            assert r.returncode != 0, (selected, r.stdout, r.stderr)
            assert not f.requests, (selected, [(q["method"], q["path"]) for q in f.requests])

        f.turns.append(msg("messages control ok"))
        r = ask(f, "qwen4-max-low")
        assert r.returncode == 0 and r.stdout.strip() == "messages control ok", (r.stdout, r.stderr)
        trace = [(q["method"], q["path"]) for q in f.requests]
        assert trace == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/messages/v1/messages"),
        ], trace
        assert f.posts[0]["body"]["model"] == "qwen4-max", f.posts[0]["body"]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])
    print("OK: A15 Messages near-misses send no HTTP; valid selector succeeds")
