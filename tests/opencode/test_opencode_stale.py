#!/usr/bin/env python3
"""OpenCode Go models: stale local config, live filtering, and no secret echo."""

import json
from pathlib import Path
import sys

from opencode_fixture import OC


PROVIDER = "opencode-go"
DISCOVERY = "/_proxy/client/v2/providers"
CATALOG_PATH = "/fixture/oc/models"
FIRST = "deepseek-v4.1-flash-low"
SECOND = "deepseek-v4-pro-high"
BLOCKED = "deepseek-v4.1-flash-fast"
ALLOWED = (FIRST, SECOND)
LOCAL_MODELS = (FIRST, SECOND, BLOCKED)
CATALOG_IDS = (FIRST, SECOND, BLOCKED, "deepseek-v4-pro", "unlisted-remote-model")


def configure(f):
    lines = [
        "default_provider: opencode-go",
        "providers:",
        "  opencode-go:",
        "    type: opencode-go",
        f'    model: "{FIRST}"',
        f'    base_url: "{f.url}/blocked-direct"',
        "    models:",
    ]
    lines.extend(f'      - "{model}"' for model in LOCAL_MODELS)
    lines.append("    allowed_models:")
    lines.extend(f'      - "{model}"' for model in ALLOWED)
    lines.extend([
        "proxy:",
        f'  url: "{f.url}"',
        f'  token: "{f.token}"',
        "  providers: [opencode-go]",
    ])
    f.config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    f.config.chmod(0o600)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def list_ids(f, *args):
    result = f.run("models", "-p", PROVIDER, *args)
    assert f.token not in result.stdout and f.token not in result.stderr, (
        args, "proxy token echoed"
    )
    assert result.returncode == 0, (args, result.returncode)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError((args, "models --json output is not JSON")) from exc
    ids = list(strings(payload))
    assert len(ids) == len(set(ids)), (args, "duplicate model IDs", ids)
    return set(ids)


def main(binary):
    with OC(binary) as f:
        configure(f)

        stale = list_ids(f, "--stale", "--json")
        assert stale == set(ALLOWED), ("stale ceiling", stale)
        assert f.requests == [], ("stale models made network requests",)

        f.catalog = {"data": [{"id": model} for model in CATALOG_IDS]}
        live = list_ids(f, "--json")
        assert live == set(ALLOWED), ("live ceiling", live)
        trace = [(request["method"], request["path"]) for request in f.requests]
        assert trace == [("GET", DISCOVERY), ("GET", CATALOG_PATH)], trace


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
    print("OK: OpenCode Go stale is local and live models honor allowed_models without secret echo")
