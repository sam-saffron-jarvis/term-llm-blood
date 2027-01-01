#!/usr/bin/env python3
"""Live opencode-go /models catalog formatting through the fixture proxy.

Run with: python3 -B tests/opencode/test_opencode_listing.py /absolute/path/to/term-llm
"""

from pathlib import Path
import json
import sys

from opencode_fixture import OC


DISCOVERY = "/_proxy/client/v2/providers"
CATALOG = "/fixture/oc/models"
COMMAND = ("models", "-p", "opencode-go")

VALID_IDS = [
    "zeta/9b:instruct",
    "deepseek-v4-pro",
    "Alpha-model.2",
    "deepseek-v4-pro",
    "acme/model_v1:tag",
    "deepseek-v4.1-flash",
    "acme/model_v1:tag",
    "Z-last",
    "deepseek-v4-pro-fast",
]
INVALID_ROWS = [
    {},
    {"id": ""},
    {"id": "-leading-dash"},
    {"id": "has space"},
    {"id": " leading-space"},
    {"id": "trailing-space "},
    {"id": "tab\tid"},
    {"id": "line\nid"},
    {"id": "snow\u96ea"},
    {"id": 42},
    {"id": None},
    {"name": "missing-id"},
    {"id": "https://example.com/model"},
    {"id": "query?value"},
    {"id": "x" * 257},
    "not-an-object",
    None,
    7,
    [],
]


def expected_ids():
    return sorted(set(VALID_IDS))


def expected_json(ids):
    return json.dumps(
        [
            {"id": model_id, "input_price": 0, "output_price": 0}
            for model_id in ids
        ],
        indent=2,
    ) + "\n"


def expected_text(ids):
    return (
        "Available models from opencode-go:\n\n"
        + "".join(f"  {model_id}\n" for model_id in ids)
        + "\nTo use a model, add to your config:\n"
        "  providers:\n"
        "    opencode-go:\n"
        "      model: <model-name>\n"
    )


def check_requests(f, start):
    requests = f.requests[start:]
    assert [(request["method"], request["path"]) for request in requests] == [
        ("GET", DISCOVERY),
        ("GET", CATALOG),
    ], requests

    discovery, catalog = requests
    assert discovery["body"] is None, discovery
    assert discovery["headers"].get("authorization") == f"Bearer {f.token}", discovery
    assert catalog["body"] is None, catalog
    assert catalog["headers"].get("authorization") == f"Bearer {f.token}", catalog
    assert catalog["headers"].get("x-opencode-client") == "term-llm", catalog
    session = catalog["headers"].get("x-opencode-session", "")
    assert session and all(0x21 <= ord(char) <= 0x7E for char in session), catalog
    assert not f.posts, f.posts


def main(binary):
    ids = expected_ids()
    with OC(binary) as f:
        f.catalog["object"] = "list"
        f.catalog["data"] = [
            {"id": model_id} for model_id in VALID_IDS
        ] + INVALID_ROWS

        start = len(f.requests)
        result = f.run(*COMMAND, "--json")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stderr == "", result.stderr
        assert result.stdout == expected_json(ids), result.stdout
        assert f.token not in result.stdout + result.stderr
        check_requests(f, start)

        start = len(f.requests)
        result = f.run(*COMMAND)
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stderr == "", result.stderr
        assert result.stdout == expected_text(ids), result.stdout
        assert f.token not in result.stdout + result.stderr
        check_requests(f, start)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]).resolve(strict=True))
    print(
        "OK: opencode-go models --json and text share one sorted deduped live "
        "catalog with auth and no POST"
    )
