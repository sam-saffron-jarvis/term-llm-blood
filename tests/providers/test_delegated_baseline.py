#!/usr/bin/env python3
"""Replay the A11 OpenRouter SSE fixture with no provider SDK installed.

Run: python3 -B tests/providers/test_delegated_baseline.py /absolute/path/to/term-llm
"""

from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

import test_custom_sdk as a11


TOKEN = "synthetic-fixture-token-1234"


def check(binary):
    with tempfile.TemporaryDirectory(prefix="blood-a33-baseline-") as tmp:
        root = Path(tmp).resolve()
        # The absolute executable path and private PATH cannot find the original
        # binary's SDK sibling, even when one was installed alongside it.
        bindir = root / "bin"
        bindir.mkdir(mode=0o700)
        native = bindir / "term-llm"
        shutil.copyfile(binary, native)
        native.chmod(0o700)
        with patch.multiple(a11, PROXY_TOKEN=TOKEN, SECRETS=(TOKEN,)), a11.running_fixture() as fixture:
            fixture.discovery["revision"] = 1
            config = root / "config" / "term-llm" / "config.yaml"
            a11.write_config(config, fixture.httpd.server_port)
            env = a11.make_env(root, fixture.origin)
            env["PATH"] = str(bindir)
            result = a11.run_ask(native, config, root, env)
            assert TOKEN.encode() not in result.stdout + result.stderr, "proxy token leaked"
            assert result.returncode == 0 and not result.stderr, a11.redact(
                f"native ask failed: rc={result.returncode}, stderr={result.stderr!r}"
            )
            assert result.stdout == f"{a11.ANSWER}\n".encode(), "wrong streamed answer"

            requests, errors = fixture.snapshot()
            assert not errors, a11.redact(f"fixture handler errors: {errors!r}")
            observed = [(req["method"], req["path"]) for req in requests]
            assert observed == [("GET", a11.DISCOVERY_PATH), ("POST", a11.CHAT_PATH)], (
                a11.redact(f"unexpected requests: {observed!r}")
            )
            discovery, chat = requests
            for req in requests:
                assert req["headers"].get("authorization") == f"Bearer {TOKEN}", (
                    "request did not use proxy authorization"
                )
            headers = discovery["headers"]
            assert "application/json" in headers.get("accept", ""), "missing discovery JSON accept"
            capabilities = headers.get("x-term-llm-proxy-capabilities", "")
            assert "mcp" in capabilities and "stall-guard" in capabilities, (
                "missing discovery capabilities"
            )
            headers = chat["headers"]
            assert headers.get("x-term-llm-proxy-app") == "term-llm", "missing proxy app attribution"
            assert headers.get("content-type", "").split(";")[0].strip() == "application/json"
            body = chat["json"]
            assert isinstance(body, dict), "chat request is not a JSON object"
            assert body.get("model") == a11.MODEL, "model override not forwarded"
            assert body.get("stream") is True and not body.get("tools"), "wrong streaming/tool settings"
            assert any(
                isinstance(message, dict) and message.get("role") == "user"
                and isinstance(message.get("content"), str) and a11.PROMPT in message["content"]
                for message in body.get("messages", [])
            ), "user prompt not forwarded"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"binary not found: {binary}")
    check(binary)
    print("OK: native OpenRouter proxy discovery, attribution and streamed ask without SDK")
