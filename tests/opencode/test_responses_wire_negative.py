#!/usr/bin/env python3
"""A14 opencode-go Responses negatives stay off the native wire.

Unsupported or mistyped suffixes, unknown Gemini variants, and invalid Qwen efforts stay SDK-only;
this fixture ships no SDK sibling, so each ask fails with no HTTP. A supported
Responses selector still works through POST /fixture/oc/responses.

Usage: python3 -B /abs/path/to/test_responses_wire_negative.py /abs/path/to/term-llm
"""

from pathlib import Path
import sys

from opencode_fixture import OC, resp


DISCOVERY = "/_proxy/client/v2/providers"
RESPONSES = "/fixture/oc/responses"
PROMPT = "a14 negative control prompt"
CONTROL, CONTROL_MODEL, CONTROL_REPLY = "gpt-6-luna-low", "gpt-6-luna", "hello"

SDK_ONLY = (
    ("unknown suffix", "gpt-6-luna-ultra"),
    ("double suffix", "gpt-6-luna-high-max"),
    ("unsupported effort for model", "grok-4.7-max"),
    ("wrong case", "GPT-6-LUNA-low"),
    ("gemini protocol", "gemini-4-argon-xhigh"),
    ("gemini protocol", "gemini-4-argon-low-low"),
    ("gemini protocol", "gemini-4-argon-contributor-max"),
    ("bad effort", "qwen4-max-medium"),
    ("bad effort", "qwen4-max-low-low"),
)


def ask_args(selected):
    return ("ask", "--text", "--no-spinner", "-p", f"opencode-go:{selected}", PROMPT)


def check_control(f):
    assert not (f.binary.parent / "term-llm-provider-sdk").exists()
    f.turns.append(resp(CONTROL_REPLY))
    r = f.run(*ask_args(CONTROL))
    assert r.returncode == 0, (CONTROL, r.returncode, r.stdout, r.stderr)
    assert r.stdout.strip() == CONTROL_REPLY, (r.stdout, r.stderr)
    assert f.token not in r.stdout and f.token not in r.stderr, "token leaked"
    trace = [(q["method"], q["path"]) for q in f.requests]
    assert trace == [("GET", DISCOVERY), ("POST", RESPONSES)], trace
    assert len(f.posts) == 1, f.posts
    post = f.posts[0]
    assert post["headers"].get("authorization") == f"Bearer {f.token}", post["headers"]
    body = post["body"]
    assert isinstance(body, dict), body
    assert body.get("model") == CONTROL_MODEL and body.get("stream") is True, body


def check_rejected(f, why, selected):
    requests, posts = len(f.requests), len(f.posts)
    r = f.run(*ask_args(selected))
    assert r.returncode != 0, (why, selected, "unexpected success", r.stdout)
    assert len(f.requests) == requests, (
        why, selected, "selector sent HTTP",
        [(q["method"], q["path"]) for q in f.requests[requests:]],
    )
    assert len(f.posts) == posts, (why, selected, "selector sent inference POST")
    assert f.token not in r.stdout and f.token not in r.stderr, (why, selected, "token leaked")


def main(binary):
    with OC(binary) as f:
        check_control(f)
        for why, selected in SDK_ONLY:
            check_rejected(f, why, selected)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]))
    print("OK: A14 negative selectors stay SDK-only with no HTTP")
