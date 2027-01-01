"""Native OpenCode Go ask failures must neither leak bodies nor retry."""

import json
import sys

from opencode_fixture import OC


def check_failure(f, case, response, marker=None):
    f.turns.append(response)
    result = f.run(
        "ask", "--text", "--no-spinner", "-p",
        "opencode-go:deepseek-v4.1-flash-max", "hello",
    )
    assert result.returncode > 0, (case, result.returncode)
    for stream, output in (("stdout", result.stdout), ("stderr", result.stderr)):
        assert f.token not in output, (case, stream, "proxy token leaked")
        if marker is not None:
            assert marker not in output, (case, stream, "response body leaked")

    assert len(f.posts) == 1, (case, len(f.posts))
    requests = [(request["method"], request["path"]) for request in f.requests]
    assert requests == [
        ("GET", "/_proxy/client/v2/providers"),
        ("POST", "/fixture/oc/chat/completions"),
    ], (case, requests)


def main():
    for status in (401, 429, 503):
        with OC(sys.argv[1]) as f:
            marker = f"fixture-private-error-body-{status}"
            body = json.dumps({"error": {"message": f"{marker} {f.token}"}})
            check_failure(f, status, (status, "application/json", body.encode()), marker)

    with OC(sys.argv[1]) as f:
        marker = "fixture-private-malformed-sse"
        # A complete SSE frame with invalid JSON, then a normal terminator.
        body = b'data: {"error": "' + marker.encode() + b'",}\n\ndata: [DONE]\n\n'
        check_failure(f, "malformed SSE", (200, "text/event-stream", body), marker)

    with OC(sys.argv[1]) as f:
        # A valid delta, but EOF before any finish reason or [DONE].
        body = (
            b'data: {"choices":[{"index":0,"delta":{"content":"partial reply"},'
            b'"finish_reason":null}]}\n\n'
        )
        check_failure(f, "truncated SSE", (200, "text/event-stream", body))

    print("OK: OpenCode Go ask errors are redacted and never retried")


if __name__ == "__main__":
    main()
