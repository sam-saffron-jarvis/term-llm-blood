#!/usr/bin/env python3
"""Global Ollama config with explicit -p chatgpt:gpt-6.2-sol-medium override.

Run with python3 -B tests/providers/test_chatgpt_override.py ./term-llm.
"""

import json
import re
from pathlib import Path

from chatgpt_driver import GPT


PROMPT = "synthetic chatgpt override check"
OLLAMA_BLOCK = (
    '  ollama:\n'
    '    model: "qwen3.8:27b-instruct"\n'
    '    base_url: "http://127.0.0.1:9"\n'
)


def config_file(g):
    """Locate the auto-discovered global config used by the fixture."""
    path = Path(g.config)
    if path.is_file():
        return path
    env = getattr(g, "env", {}) or {}
    candidates = []
    if env.get("TERM_LLM_CONFIG"):
        candidates.append(Path(env["TERM_LLM_CONFIG"]))
    if env.get("XDG_CONFIG_HOME"):
        xdg = Path(env["XDG_CONFIG_HOME"])
        candidates += [xdg / "term-llm" / "config.yaml",
                       xdg / "term-llm" / "config.yml"]
    if env.get("HOME"):
        home = Path(env["HOME"])
        candidates += [home / ".config" / "term-llm" / "config.yaml",
                       home / ".config" / "term-llm" / "config.yml"]
    candidates += [path / "term-llm" / "config.yaml",
                   path / "term-llm" / "config.yml",
                   path / "config.yaml", path / "config.yml"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    if path.is_dir():
        for pattern in ("config.yaml", "config.yml"):
            found = sorted(path.rglob(pattern))
            if found:
                return found[0]
    raise AssertionError("gpt driver global config file not found")


def make_global_ollama(g):
    """Keep proxy/chatgpt settings, but make Ollama the global default."""
    path = config_file(g)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    replaced = False
    updated = []
    for line in lines:
        match = re.match(r"^default_provider\s*:", line)
        if match and not replaced:
            updated.append("default_provider: ollama")
            replaced = True
        else:
            updated.append(line)
    assert replaced, f"fixture config lacks default_provider:\n{text}"

    final = []
    inserted = False
    for line in updated:
        final.append(line)
        if not inserted and re.match(r"^providers\s*:\s*(#.*)?$", line):
            final.extend(OLLAMA_BLOCK.splitlines())
            inserted = True
    assert inserted, f"fixture config lacks a top-level providers block:\n{text}"
    path.write_text("\n".join(final) + "\n", encoding="utf-8")
    return path


def main():
    with GPT() as g:
        path = make_global_ollama(g)
        result = g.run("ask", "-p", "chatgpt:gpt-6.2-sol-medium", PROMPT)
        assert result.returncode == 0, (result.returncode, result.stdout,
                                         result.stderr, path.read_text())
        assert result.stdout.strip() == b"HELLO-GPT", result.stdout
        assert result.stderr == b"", result.stderr
        assert len(g.requests) == 1, g.requests
        request = g.requests[0]
        assert request.get("model") == "gpt-6.2-sol", request.get("model")
        reasoning = request.get("reasoning")
        assert isinstance(reasoning, dict), reasoning
        assert reasoning.get("effort") == "medium", reasoning
        assert request.get("stream") is True, request.get("stream")
        assert request.get("store") is False, request.get("store")
        assert PROMPT in json.dumps(request), request
        assert g.gets >= 1, g.gets


if __name__ == "__main__":
    main()
    print("OK: -p chatgpt model overrides global Ollama config with medium effort")
