"""Compare A12's direct OpenCode Go request with the pinned Go wire contract.

Set GO_TERM_LLM to the absolute path of the pinned v0.9.169 executable to
also compare against a live capture from that CLI on the same local fixture.
"""

import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from opencode_fixture import OC, answer

MODEL = "deepseek-v4.1-flash"
PROVIDER = f"opencode-go:{MODEL}-max"
PROMPT = "Say the fixture parity marker."
REPLY = "fixture parity marker"
KEY = "fixture-direct-key"

# Go 721c9686: splitOpenCodeGoModelEffort + the opencompat chat transport.
GO_WIRE = {
    "method": "POST",
    "path": "/v1/chat/completions",
    "authorization": f"Bearer {KEY}",
    "client": "term-llm",
    "has_session": True,
    "model": MODEL,
    "effort": "max",
    "stream": True,
    "include_usage": True,
    "has_user_prompt": True,
}


def direct_env(root, origin, config):
    # Don't inherit proxy selection, credentials, endpoints or config paths.
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    config_dir = home / ".config"
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config_dir),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "TERM_LLM_CONFIG": str(config),
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "OPENCODE_CATALOG_BASE_URL": origin,
    }
    text = (
        "default_provider: opencode-go\n"
        "provider_discovery: config\n"
        "providers:\n"
        "  opencode-go:\n"
        "    type: opencode-go\n"
        f"    model: {MODEL}\n"
        f'    base_url: "{origin}/v1"\n'
        f'    api_key: "{KEY}"\n'
    )
    # Go reads its standard XDG config path; A12 uses TERM_LLM_CONFIG.
    xdg_config = config_dir / "term-llm/config.yaml"
    for path in (config, xdg_config):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return env


def text_content(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if part.get("type") == "text")
    return ""


def capture(f, run):
    first_request, first_post = len(f.requests), len(f.posts)
    f.turns.append(answer(REPLY))
    result = run()
    assert result.returncode == 0, f"ask failed with exit status {result.returncode}"
    assert REPLY in result.stdout, "expected the fixture's streamed answer"
    requests = f.requests[first_request:]
    posts = f.posts[first_post:]
    assert len(posts) == 1, f"expected one inference POST, got {len(posts)}"
    assert all((r["method"], r["path"]) in {
        ("GET", "/v1/models"), ("GET", "/api.json"), ("POST", "/v1/chat/completions")
    } for r in requests), "unexpected request for a direct provider"
    post = posts[0]
    body, headers = post["body"], post["headers"]
    return {
        "method": post["method"],
        "path": post["path"],
        "authorization": headers.get("authorization"),
        "client": headers.get("x-opencode-client"),
        "has_session": bool(headers.get("x-opencode-session")),
        "model": body.get("model"),
        "effort": body.get("reasoning_effort"),
        "stream": body.get("stream") is True,
        "include_usage": body.get("stream_options", {}).get("include_usage") is True,
        "has_user_prompt": any(
            msg.get("role") == "user" and PROMPT in text_content(msg)
            for msg in body.get("messages", [])
        ),
    }


def main():
    go = os.environ.get("GO_TERM_LLM")
    if go:
        assert Path(go).is_absolute(), "GO_TERM_LLM must be an absolute path to the pinned CLI"
    with OC(sys.argv[1]) as f:
        origin = urlsplit(f.url)
        assert origin.scheme == "http" and origin.hostname in {"127.0.0.1", "::1"}
        env = direct_env(f.root / "a12-parity", f.url, f.config)
        f.env.clear()
        f.env.update(env)
        args = ("-p", PROVIDER, PROMPT)
        actual = capture(f, lambda: f.run("ask", "--text", "--no-spinner", *args))
        assert actual == GO_WIRE, (actual, GO_WIRE)
        if go:
            go_root = f.root / "go-parity"
            go_env = direct_env(go_root, f.url, go_root / "direct.yaml")
            go_wire = capture(f, lambda: subprocess.run(
                [go, "ask", "--text", "--no-session", *args], cwd=go_root, env=go_env,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
            ))
            assert actual == go_wire, (actual, go_wire)
    print("A12 direct Go wire parity: OK" + (" (CLI capture)" if go else " (static contract)"))


if __name__ == "__main__":
    main()
