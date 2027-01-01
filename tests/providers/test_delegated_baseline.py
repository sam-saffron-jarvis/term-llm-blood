#!/usr/bin/env python3
"""Replay the OpenRouter SSE fixture with no provider SDK installed.

Run: python3 -B tests/providers/test_delegated_baseline.py /absolute/path/to/term-llm
"""

from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

import test_custom_sdk as custom_sdk


TOKEN = "synthetic-fixture-token-1234"


def check(binary):
    with tempfile.TemporaryDirectory(prefix="blood-baseline-") as tmp:
        root = Path(tmp).resolve()
        # The absolute executable path and private PATH cannot find the original
        # binary's SDK sibling, even when one was installed alongside it.
        bindir = root / "bin"
        bindir.mkdir(mode=0o700)
        native = bindir / "term-llm"
        shutil.copyfile(binary, native)
        native.chmod(0o700)
        with patch.multiple(custom_sdk, PROXY_TOKEN=TOKEN, SECRETS=(TOKEN,)), custom_sdk.running_fixture() as fixture:
            fixture.discovery["revision"] = 1
            config = root / "config" / "term-llm" / "config.yaml"
            custom_sdk.write_config(config, fixture.httpd.server_port)
            env = custom_sdk.make_env(root, fixture.origin)
            env["PATH"] = str(bindir)
            result = custom_sdk.run_ask(native, config, root, env)
            assert TOKEN.encode() not in result.stdout + result.stderr, "proxy token leaked"
            assert result.returncode == 0 and not result.stderr, custom_sdk.redact(
                f"native ask failed: rc={result.returncode}, stderr={result.stderr!r}"
            )
            assert result.stdout == f"{custom_sdk.ANSWER}\n\n".encode(), "wrong streamed answer"

            requests, errors = fixture.snapshot()
            assert not errors, custom_sdk.redact(f"fixture handler errors: {errors!r}")
            observed = [(req["method"], req["path"]) for req in requests]
            assert observed == [("GET", custom_sdk.DISCOVERY_PATH), ("POST", custom_sdk.CHAT_PATH)], (
                custom_sdk.redact(f"unexpected requests: {observed!r}")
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
            assert body.get("model") == custom_sdk.MODEL, "model override not forwarded"
            assert body.get("stream") is True and not body.get("tools"), "wrong streaming/tool settings"
            assert any(
                isinstance(message, dict) and message.get("role") == "user"
                and isinstance(message.get("content"), str) and custom_sdk.PROMPT in message["content"]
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
