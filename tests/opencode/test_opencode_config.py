#!/usr/bin/env python3
"""A12 opencode-go config precedence and discovery tests.

Run: python3 -B tests/opencode/test_opencode_config.py /absolute/path/to/term-llm

Only existing YAML keys are used (default_provider, providers.<name>.model,
ask.provider, ask.model, proxy.{url,token,providers}); no new keys.
All providers and credentials are synthetic loopback fixtures via OC.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from opencode_fixture import OC, answer


PROMPT = "hello"
REPLY_DEFAULT = "A12-CONFIG-ASK-DEFAULT"
REPLY_INLINE = "A12-CONFIG-INLINE-MAX"
REPLY_PROVIDER = "A12-CONFIG-PROVIDER-MODEL"

POST_PATH = "/fixture/oc/chat/completions"


def write_config(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def config_text(f, *, default_provider=None, provider_model=None,
                ask_provider=None, ask_model=None) -> str:
    lines = []
    if default_provider is not None:
        lines.append(f"default_provider: {default_provider}")
    if provider_model is not None:
        lines.extend([
            "providers:",
            "  opencode-go:",
            f"    model: {provider_model}",
        ])
    if ask_provider is not None or ask_model is not None:
        lines.append("ask:")
        if ask_provider is not None:
            lines.append(f"  provider: {ask_provider}")
        if ask_model is not None:
            lines.append(f"  model: {ask_model}")
    lines.extend([
        "proxy:",
        f"  url: {json.dumps(f.url)}",
        f"  token: {json.dumps(f.token)}",
        "  providers:",
        "    - opencode-go",
    ])
    return "\n".join(lines) + "\n"


def check_ask(f, result, reply, expected_posts, model, effort=None):
    assert result.returncode == 0, result.stderr
    assert reply in result.stdout, result.stdout
    assert len(f.posts) == expected_posts, len(f.posts)
    post = f.posts[-1]
    assert post["method"] == "POST"
    assert post["path"] == POST_PATH, post["path"]
    body = post["body"]
    assert isinstance(body, dict)
    assert body.get("model") == model, body.get("model")
    if effort is not None:
        assert body.get("reasoning_effort") == effort, body.get("reasoning_effort")


def check(f):
    explicit = write_config(
        f.root / "explicit" / "config.yaml",
        config_text(
            f,
            default_provider="opencode-go",
            provider_model="deepseek-v4.1-flash",
            ask_provider="opencode-go",
            ask_model="deepseek-v4-pro",
        ),
    )
    # Distinct file referenced by TERM_LLM_CONFIG: --config must win over it.
    shadow = write_config(
        f.root / "shadow" / "config.yaml",
        config_text(
            f,
            default_provider="opencode-go",
            provider_model="deepseek-v4-pro-fast",
        ),
    )
    f.turns.extend([answer(REPLY_DEFAULT), answer(REPLY_INLINE),
                    answer(REPLY_PROVIDER)])

    base_env = dict(f.env)
    try:
        # 1. Explicit --config beats TERM_LLM_CONFIG; ask command defaults
        #    (ask.model) beat the provider's configured model.
        f.env["TERM_LLM_CONFIG"] = str(shadow)
        result = f.run("--config", str(explicit), "ask", "--text",
                       "--no-spinner", PROMPT)
        check_ask(f, result, REPLY_DEFAULT, 1, "deepseek-v4-pro")

        # 2. Inline -p NAME:MODEL overrides ask defaults and provider model;
        #    the existing selector's effort suffix maps to the wire fields.
        result = f.run("--config", str(explicit), "ask", "--text",
                       "--no-spinner", "-p",
                       "opencode-go:deepseek-v4.1-flash-max", PROMPT)
        check_ask(f, result, REPLY_INLINE, 2, "deepseek-v4.1-flash", "max")
    finally:
        f.env.clear()
        f.env.update(base_env)

    xdg = (f.root / "custom-xdg").resolve()
    home = (f.root / "custom-home").resolve()
    write_config(
        xdg / "term-llm" / "config.yaml",
        config_text(
            f,
            default_provider="opencode-go",
            provider_model="deepseek-v4-pro-fast",
            ask_provider="ollama",
            ask_model="deepseek-v4.1-flash",
        ),
    )
    write_config(
        home / ".config" / "term-llm" / "config.yaml",
        config_text(
            f,
            default_provider="ollama",
            ask_provider="ollama",
            ask_model="home-discovery-marker:tag",
        ),
    )

    try:
        f.env.clear()
        f.env.update(base_env)
        for key in ("TERM_LLM_CONFIG", "BLOOD_MODEL", "BLOOD_BASE_URL"):
            f.env.pop(key, None)
        f.env["HOME"] = str(home)
        f.env["XDG_CONFIG_HOME"] = str(xdg)

        # 3. Custom XDG discovery plus provider-specific model precedence:
        #    provider-only -p uses opencode-go's configured model, not the
        #    ask.model configured for the ollama provider.
        result = f.run("ask", "--text", "--no-spinner", "-p", "opencode-go",
                       PROMPT)
        check_ask(f, result, REPLY_PROVIDER, 3, "deepseek-v4-pro-fast")

        # XDG discovery outranks HOME while XDG_CONFIG_HOME is set.
        result = f.run("config", "show")
        assert result.returncode == 0, result.stderr
        assert "deepseek-v4.1-flash" in result.stdout, result.stdout
        assert "home-discovery-marker:tag" not in result.stdout, result.stdout

        # Without XDG_CONFIG_HOME, custom HOME discovery applies.
        f.env.pop("XDG_CONFIG_HOME", None)
        result = f.run("config", "show")
        assert result.returncode == 0, result.stderr
        assert "home-discovery-marker:tag" in result.stdout, result.stdout
        assert "deepseek-v4.1-flash" not in result.stdout, result.stdout
    finally:
        f.env.clear()
        f.env.update(base_env)

    assert len(f.posts) == 3, len(f.posts)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"not an executable file: {binary}")
    with OC(sys.argv[1]) as f:
        check(f)
    print("OK: opencode-go config defaults, inline override, --config and HOME/XDG discovery")


if __name__ == "__main__":
    main()
