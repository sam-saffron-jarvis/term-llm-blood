#!/usr/bin/env python3
"""Check helperless opencode-go editing without writing the proposed change.

Run with: python3 -B tests/opencode/test_opencode_edit.py /absolute/path/to/term-llm
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer


MODEL = "deepseek-v4.1-flash"
TARGET = "edit-note.txt"
REQUEST = "Replace the draft status with reviewed."
BEFORE = "title: synthetic note\nstatus: draft\nowner: fixture\n"
PROPOSAL = (
    f"[FILE: {TARGET}]\n"
    "<<<<<<< SEARCH\n"
    "status: draft\n"
    "=======\n"
    "status: reviewed\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
)
EXPECTED_DIFF = (
    f"--- {TARGET}\n"
    f"+++ {TARGET}\n"
    "@@ -1,3 +1,3 @@\n"
    " title: synthetic note\n"
    "-status: draft\n"
    "+status: reviewed\n"
    " owner: fixture\n"
)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")

    with OC(sys.argv[1]) as f:
        target = f.root / TARGET
        target.write_bytes(BEFORE.encode("utf-8"))
        before = target.stat()
        f.turns.append(answer(PROPOSAL))

        result = f.run(
            "edit", "--dry-run", "--no-session", "-p", f"opencode-go:{MODEL}",
            "-f", TARGET, REQUEST,
        )

        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == EXPECTED_DIFF, result.stdout
        assert "Apply?" not in result.stderr, result.stderr
        assert f.token not in result.stdout + result.stderr
        assert target.read_bytes() == BEFORE.encode("utf-8")
        after = target.stat()
        assert (after.st_ino, after.st_mode, after.st_mtime_ns) == (
            before.st_ino, before.st_mode, before.st_mtime_ns,
        ), (after, before)

        requests = [(item["method"], item["path"]) for item in f.requests]
        assert requests == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
        ], requests
        post, = f.posts
        assert post["headers"].get("authorization") == f"Bearer {f.token}"
        assert post["headers"].get("x-opencode-client") == "term-llm"
        body = post["body"]
        assert body.get("model") == MODEL, body
        assert body.get("stream") is True, body
        assert not body.get("tools"), body
        messages = body["messages"]
        assert [message["role"] for message in messages] == ["system", "user"], messages
        payload = json.loads(messages[1]["content"])
        assert payload.get("target") == TARGET, payload
        assert payload.get("snapshot") == BEFORE, payload
        assert payload.get("request") == REQUEST, payload

    print("OK: helperless opencode-go edit prints the dry-run diff without writing the target")


if __name__ == "__main__":
    main()
