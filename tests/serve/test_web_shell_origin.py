#!/usr/bin/env python3
"""Run: python3 -B tests/serve/test_web_shell_origin.py /absolute/path/to/term-llm."""

import json
import sys

from web_fixture import Web


def check(binary):
    with Web(binary) as w:
        path = "/ui/v1/models"
        status, _, body = w.get(path, headers={"Origin": f"http://127.0.0.1:{w.port}"})
        assert status == 200, (status, body)
        assert isinstance(json.loads(body), dict), body

        status, _, body = w.get(path, headers={"Origin": "https://foreign.example"})
        assert status == 403, (status, body)


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: models accepts same-origin reads and rejects foreign origins")
