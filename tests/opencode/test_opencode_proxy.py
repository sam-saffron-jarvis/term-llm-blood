#!/usr/bin/env python3
"""A12 OpenCode Go happy proxy discovery with unrelated routes and scoped auth.

Run with:
  python3 -B tests/opencode/test_opencode_proxy.py /absolute/path/to/term-llm
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer


DISCOVERY_PATH = "/_proxy/client/v2/providers"
ROUTE_PREFIX = "/fixture/oc/"
CHAT_PATH = ROUTE_PREFIX + "chat/completions"
DIRECT_KEY = "a12-synthetic-direct-key-must-not-be-forwarded"
CUSTOM_HEADER = "x-fixture-direct"
CUSTOM_VALUE = "a12-synthetic-direct-header-must-not-be-forwarded"
PROMPT = "hello through the isolated opencode-go proxy"
REPLY = "synthetic proxy reply"

# The primary route is the nested /fixture/oc/ mount. Other advertised v2
# routes are unrelated and must not displace it.
DISCOVERY = {
    "revision": 11,
    "providers": [
        {
            "id": "chatgpt",
            "family": "inference",
            "routes": [{
                "name": "chatgpt",
                "profile": "chatgpt",
                "local_prefix": "/fixture/chatgpt/",
                "websocket": True,
            }],
        },
        {
            "id": "openrouter",
            "family": "inference",
            "routes": [{
                "name": "openrouter",
                "profile": "openrouter",
                "local_prefix": "/fixture/openrouter/",
                "websocket": False,
            }],
        },
        {
            "id": "opencode-go-messages",
            "family": "inference",
            "routes": [{
                "name": "opencode-go-messages",
                "profile": "opencode-go-messages",
                "local_prefix": "/fixture/oc-messages/",
                "websocket": False,
            }],
        },
        {
            "id": "opencode-go",
            "family": "inference",
            "routes": [{
                "name": "opencode-go",
                "profile": "opencode-go",
                "local_prefix": ROUTE_PREFIX,
                "websocket": False,
            }],
        },
    ],
}


def proxy_config(f):
    return (
        "default_provider: opencode-go\n"
        "providers:\n"
        "  opencode-go:\n"
        "    model: deepseek-v4.1-flash\n"
        f"    api_key: {json.dumps(DIRECT_KEY)}\n"
        f"    base_url: {json.dumps(f.url + '/v1')}\n"
        "    headers:\n"
        f"      X-Fixture-Direct: {json.dumps(CUSTOM_VALUE)}\n"
        "proxy:\n"
        f"  url: {json.dumps(f.url)}\n"
        f"  token: {json.dumps(f.token)}\n"
        "  providers: [opencode-go]\n"
    )


def check(f):
    f.discovery.clear()
    f.discovery.update(DISCOVERY)
    f.config.write_text(proxy_config(f), encoding="utf-8")
    f.config.chmod(0o600)
    f.turns = [answer(REPLY)]

    result = f.run(
        "ask", "--text", "--no-spinner",
        "-p", "opencode-go:deepseek-v4.1-flash-max",
        PROMPT,
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == "", result.stderr
    assert result.stdout.strip() == REPLY, result.stdout
    combined = result.stdout + result.stderr
    for secret in (f.token, DIRECT_KEY, CUSTOM_VALUE):
        assert secret not in combined, "fixture credential leaked to output"

    summary = [(request["method"], request["path"]) for request in f.requests]
    assert summary == [("GET", DISCOVERY_PATH), ("POST", CHAT_PATH)], summary
    assert len(f.posts) == 1 and f.posts[0]["path"] == CHAT_PATH, f.posts

    # Scoped proxy auth is used everywhere; local direct credentials and
    # custom headers never leave the configured direct provider path.
    for request in f.requests:
        headers = request["headers"]
        assert headers.get("authorization") == "Bearer " + f.token, headers
        assert CUSTOM_HEADER not in headers, headers
        for value in headers.values():
            assert DIRECT_KEY not in value, "configured direct key sent to proxy"
            assert CUSTOM_VALUE not in value, "configured custom header sent to proxy"
        if request["body"] is not None:
            body_text = json.dumps(request["body"], ensure_ascii=False)
            assert DIRECT_KEY not in body_text, "configured direct key in proxy body"
            assert CUSTOM_VALUE not in body_text, "configured custom header in proxy body"

    chat_headers = f.requests[1]["headers"]
    assert chat_headers.get("x-opencode-client") == "term-llm", chat_headers
    session = chat_headers.get("x-opencode-session")
    assert isinstance(session, str) and session, chat_headers
    assert session.strip() == session, session

    body = f.requests[1]["body"]
    assert isinstance(body, dict), body
    assert body.get("model") == "deepseek-v4.1-flash", body.get("model")


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with OC(sys.argv[1]) as f:
        check(f)
    print("OK: opencode-go proxy route retained, scoped auth and attribution sent, direct config withheld")


if __name__ == "__main__":
    main()
