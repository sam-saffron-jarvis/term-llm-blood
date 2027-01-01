"""Exercise the API-only Chat Completions admission and storage boundary."""

import json
from pathlib import Path
import sys

from completions_fixture import Scenario


BASE = "/audit"
COMPLETIONS = BASE + "/v1/chat/completions"
TOKEN = "synthetic-a49-stateless-token"
AUTH = {"Authorization": "Bearer " + TOKEN}
SESSION_HEADERS = {
    "x-session-id", "x-session-number", "x-response-id", "x-term-llm-session-id",
}


def check_no_history(root):
    for pattern in ("web.sqlite3*", "sessions.db*"):
        artifacts = list(root.rglob(pattern))
        assert not artifacts, [str(path.relative_to(root)) for path in artifacts]


def check(binary):
    prompt = [{"role": "user", "content": "  synthetic stateless input  "}]
    request = {"messages": prompt}
    tool = {"type": "function", "function": {"name": "fixture_noop"}}
    rejected = (
        ("tool declaration", "", {"tools": [tool]}, {}),
        ("tool choice", "", {"tool_choice": "none"}, {}),
        ("content parts", "", {
            "messages": [{"role": "user", "content": [{"type": "text", "text": "fixture"}]}],
        }, {}),
        ("session header", "", {}, {"X-Term-LLM-Session-ID": "fixture-session"}),
        ("request key", "", {}, {"Idempotency-Key": "fixture-request"}),
        ("session query", "?selected_session=fixture-session", {}, {}),
        ("provider query", "?provider=ollama", {}, {}),
        ("session field", "", {"session_id": "fixture-session"}, {}),
        ("continuation field", "", {"previous_response_id": "fixture-response"}, {}),
        ("client message ID", "", {"client_message_id": "fixture-message"}, {}),
        ("provider field", "", {"provider": "ollama"}, {}),
        ("provider-qualified model", "", {"model": "ollama:tiny"}, {}),
        ("different model tag", "", {"model": "tiny:other"}, {}),
    )
    with Scenario(binary, base=BASE, flags=("--token", TOKEN)) as api:
        check_no_history(api.root)
        for label, suffix, fields, headers in rejected:
            status, _, _ = api.request(
                "POST", COMPLETIONS + suffix, {**request, **fields}, {**AUTH, **headers},
            )
            assert not api.posts, f"{label} reached the configured upstream"
            assert status == 400, (label, status)

        status, headers, body = api.request("POST", COMPLETIONS, {**request, "stream": True}, AUTH)
        assert status == 200, status
        assert headers.get("content-type", "").split(";", 1)[0] == "text/event-stream"
        assert not SESSION_HEADERS.intersection(headers), "stateless SSE exposed session headers"
        data = [line.removeprefix(b"data: ") for line in body.splitlines() if line.startswith(b"data: ")]
        assert data and data[-1] == b"[DONE]", "missing successful SSE terminator"
        choices = [json.loads(frame)["choices"][0] for frame in data[:-1]]
        assert choices and choices[-1]["finish_reason"] == "stop"
        assert "".join(choice["delta"].get("content", "") for choice in choices) == "hello world"
        upstream, = api.posts
        assert upstream["model"] == "tiny" and upstream["messages"] == prompt
        assert not upstream.get("tools"), "valid request enabled upstream tools"

        # Authenticate these probes so a 404 proves routing, not just missing credentials.
        for path in ("", "/", "/index.html", "/s/fixture-session", "/live",
                     "/v1/events", "/v1/sessions", "/v1/sessions/fixture-session", "/v1/sidebar"):
            connection, response = api.open("GET", BASE + path, headers=AUTH)
            try:
                assert response.status == 404, (path, response.status)
                assert response.getheader("Location") is None, path
            finally:
                response.close()
                connection.close()
        status, _, _ = api.request("POST", BASE + "/v1/responses", {"input": "fixture"}, AUTH)
        assert status == 404, status
        assert len(api.posts) == 1, "a browser route reached the upstream"
        check_no_history(api.root)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_completions_stateless.py /absolute/blood-executable")
    check(sys.argv[1])
