#!/usr/bin/env python3
"""A17 serves the web shell and API only under the configured mount."""

import json
from pathlib import Path
import sys

from web_fixture import Web


def main(binary):
    base = "/team/chat"
    with Web(binary, "--base-path", base + "/") as w:
        status, headers, _ = w.get(base)
        assert 300 <= status < 400 and headers.get("location") == base + "/", (
            status, headers,
        )

        status, headers, _ = w.get(base + "/")
        assert status == 200 and "text/html" in headers.get("content-type", ""), (
            status, headers,
        )

        status, _, body = w.get(base + "/v1/health")
        assert status == 200 and json.loads(body)["status"] == "ok", (status, body)

        for path in ("/", "/v1/health", "/ui/", "/ui/v1/health", "/team/",
                     base + "-other/", base + "-other/v1/health"):
            status, headers, _ = w.get(path)
            assert status == 404, (path, status, headers)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])
    print("OK: A17 nested web mount redirects and isolates routes")
