"""Check direct OpenCode Go Responses wire against pinned Go v0.9.169.

Optionally set GO_TERM_LLM to the absolute path of the pinned executable to
capture its request on the same loopback fixture.
"""

import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from opencode_fixture import OC, resp
from test_opencode_parity import PROMPT, REPLY, direct_env

MODEL = "muse-spark-1.3-contributor"
GO_WIRE = {
    "path": "/v1/responses",
    "model": MODEL,
    "stream": True,
    "store": False,
    "include": ["reasoning.encrypted_content"],
    "user_input": [{"type": "message", "role": "user", "content": PROMPT}],
}


def capture(f, run):
    first_request, first_post = len(f.requests), len(f.posts)
    f.turns.append(resp(REPLY))
    result = run()
    assert result.returncode == 0, f"ask failed with exit status {result.returncode}"
    assert REPLY in result.stdout, "expected the fixture's streamed answer"
    posts = f.posts[first_post:]
    assert len(posts) == 1, f"expected one inference POST, got {len(posts)}"
    assert all((r["method"], r["path"]) in {
        ("GET", "/v1/models"), ("GET", "/api.json"), ("POST", "/v1/responses"),
    } for r in f.requests[first_request:]), "unexpected request for a direct provider"
    post = posts[0]
    body = post["body"]
    assert body.get("stream") is True and body.get("store") is False
    assert not body.get("tools"), "expected a tool-free request"
    return {
        **{key: body.get(key) for key in ("model", "stream", "store", "include")},
        "path": post["path"],
        "user_input": [item for item in body["input"] if item.get("role") == "user"],
    }


def main():
    go = os.environ.get("GO_TERM_LLM")
    if go:
        assert Path(go).is_absolute(), "GO_TERM_LLM must be an absolute path to the pinned CLI"
    with OC(sys.argv[1]) as f:
        origin = urlsplit(f.url)
        assert origin.scheme == "http" and origin.hostname in {"127.0.0.1", "::1"}
        # Go's direct base disables public metadata; this model routes to Responses even without it.
        f.catalog = {"data": []}
        loopback_env = f.env.copy()
        f.env.update(direct_env(f.root / "a14-parity", f.url, f.config))
        args = ("-p", f"opencode-go:{MODEL}", PROMPT)
        actual = capture(f, lambda: f.run("ask", "--text", "--no-spinner", *args))
        assert actual == GO_WIRE, (actual, GO_WIRE)
        if go:
            go_root = f.root / "go-parity"
            go_env = {**loopback_env, **direct_env(go_root, f.url, go_root / "direct.yaml")}
            go_wire = capture(f, lambda: subprocess.run(
                [go, "ask", "--text", "--no-session", *args], cwd=go_root, env=go_env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            ))
            assert actual == go_wire, (actual, go_wire)
    print("A14 direct Go wire parity: OK" + (" (CLI capture)" if go else " (static contract)"))


if __name__ == "__main__":
    main()
