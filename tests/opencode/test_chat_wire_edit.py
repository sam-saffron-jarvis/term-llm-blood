#!/usr/bin/env python3
"""Approve a native glm-5.3 edit with no SDK helper installed beside the CLI.

Run with: python3 -B tests/opencode/test_chat_wire_edit.py /absolute/path/to/term-llm
"""

import json
from pathlib import Path
import sys

from edit_fixture import EditPty
from opencode_fixture import OC, answer


MODEL = "glm-5.3"
TARGET = "edit-note.txt"
REQUEST = "Replace the draft status with reviewed."
BEFORE = "title: synthetic note\nstatus: draft\nowner: fixture\n"
AFTER = "title: synthetic note\nstatus: reviewed\nowner: fixture\n"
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
        # OC copies just the executable: the SDK fallback cannot find its sibling.
        assert list(f.binary.parent.iterdir()) == [f.binary]
        target = f.root / TARGET
        target.write_bytes(BEFORE.encode("utf-8"))
        f.turns.append(answer(PROPOSAL))

        argv = [str(f.binary), "edit", "--no-session", "-p", f"opencode-go:{MODEL}",
                "-f", TARGET, REQUEST]
        cli = EditPty(argv, f.root, dict(f.env, TERM="xterm-256color"), rows=40, cols=110)
        try:
            for line in EXPECTED_DIFF.splitlines():
                cli.expect(line)
            cli.expect("Apply? y/n (Esc declines)")
            assert target.read_bytes() == BEFORE.encode("utf-8")
            cli.send(b"y")
            code, output = cli.finish()
        finally:
            cli.close()

        assert code == 0, (code, output)
        assert f.token.encode("utf-8") not in output
        assert target.read_bytes() == AFTER.encode("utf-8")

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

    print("OK: helperless glm-5.3 edit previews and applies the approved change")


if __name__ == "__main__":
    main()
