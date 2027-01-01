#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_opencode_nohelper.py /absolute/path/to/term-llm."""

from pathlib import Path
import sys

from opencode_fixture import OC, answer


UNSUPPORTED = "gemini-4-argon-ultra"
SUPPORTED = "deepseek-v4.1-flash-max"
WIRE_MODEL = "deepseek-v4.1-flash"
PROMPT = "hello"
REPLY = "native opencode-go answer"
DISCOVERY = "/_proxy/client/v2/providers"
OC_CHAT = "/fixture/oc/chat/completions"


def check(binary):
    with OC(binary) as f:
        # The unsupported model stays on the SDK path. This copy has no
        # provider SDK sibling, so it must fail without any traffic or direct
        # fallback.
        unsupported = f.run(
            "ask", "--text", "--no-spinner",
            "-p", f"opencode-go:{UNSUPPORTED}", PROMPT,
        )
        assert unsupported.returncode != 0, (
            f"unsupported model unexpectedly succeeded: {unsupported.stdout!r}"
        )
        assert f.posts == [], f"unsupported model sent inference: {f.posts!r}"
        assert f.requests == [], (
            f"unsupported model sent traffic without the SDK sibling: {f.requests!r}"
        )

        # A supported DeepSeek selector is handled natively and succeeds
        # without the SDK sibling, with no fallback to direct inference.
        f.turns.append(answer(REPLY))
        before = len(f.requests)
        supported = f.run(
            "ask", "--text", "--no-spinner",
            "-p", f"opencode-go:{SUPPORTED}", PROMPT,
        )
        assert supported.returncode == 0, (
            f"supported selector failed without SDK: rc={supported.returncode} "
            f"stdout={supported.stdout!r} stderr={supported.stderr!r}"
        )
        assert REPLY in supported.stdout, f"missing reply: {supported.stdout!r}"
        assert f.token not in supported.stdout and f.token not in supported.stderr, (
            "fake proxy token leaked into output"
        )

        new = f.requests[before:]
        summary = [(request["method"], request["path"]) for request in new]
        assert summary == [("GET", DISCOVERY), ("POST", OC_CHAT)], summary
        for request in new:
            assert request["headers"].get("authorization") == f"Bearer {f.token}", (
                f"missing proxy bearer token on {request['path']}"
            )
        all_summary = [(r["method"], r["path"]) for r in f.requests]
        assert all_summary == [("GET", DISCOVERY), ("POST", OC_CHAT)], (
            f"SDK or direct fallback traffic observed: {all_summary!r}"
        )

        post = new[1]
        body = post["body"]
        assert isinstance(body, dict), "OC chat body is not a JSON object"
        assert body.get("model") == WIRE_MODEL, (
            f"wrong OC wire model: {body.get('model')!r}"
        )
        assert body.get("reasoning_effort") == "max", (
            f"wrong OC reasoning effort: {body.get('reasoning_effort')!r}"
        )
        assert body.get("stream") is True, "OC chat request is not streaming"
        assert post["headers"].get("x-opencode-client") == "term-llm", (
            "missing opencode client attribution"
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: opencode-go unsupported model stays SDK without traffic and DeepSeek runs without SDK")
