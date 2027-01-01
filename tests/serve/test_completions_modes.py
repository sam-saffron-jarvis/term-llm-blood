#!/usr/bin/env python3
"""Compare API-only and browser-enabled route exposure at both mounts."""
import json
import socket
import sys

from completions_fixture import Scenario


MODES = (("api",), ("web",), ("web", "api"))


def assert_health(server, mount):
    path = mount + "/healthz"
    status, headers, body = server.request("GET", path)
    assert status == 200, ("GET", path, status, body)
    assert headers.get("content-type", "").startswith("application/json"), headers
    assert json.loads(body) == {"status": "ok"}, body

    # http.client discards HEAD bodies even if the server mistakenly sends one.
    request = (
        f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n"
        "Connection: close\r\n\r\n"
    )
    with socket.create_connection(("127.0.0.1", server.port), timeout=3) as conn:
        conn.sendall(request.encode("ascii"))
        with conn.makefile("rb") as response:
            head, separator, body = response.read(16384).partition(b"\r\n\r\n")
    assert separator and head.split(b"\r\n", 1)[0].split()[1:2] == [b"200"], head
    assert b"\r\ncontent-type: application/json" in head.lower(), head
    assert body == b"", body


def assert_not_exposed(server, path):
    status, headers, body = server.request("GET", path)
    assert status == 404, (path, status, body[:200])
    assert "location" not in headers, (path, headers)
    assert "text/html" not in headers.get("content-type", "").lower(), (path, headers)
    assert b"<html" not in body.lower(), (path, body[:200])


def assert_api_routes(server, mount):
    assert_health(server, mount)
    for route, key, value in (("models", "id", "tiny"), ("providers", "name", "ollama")):
        status, _, body = server.request("GET", f"{mount}/v1/{route}")
        assert status == 200, (route, status, body)
        assert any(row.get(key) == value for row in json.loads(body)["data"]), (route, body)

    # Distinguish the Completions handler from a missing route without inference.
    status, _, body = server.request("POST", mount + "/v1/chat/completions", {})
    assert status == 400, (status, body)
    error = json.loads(body)["error"]
    assert error["type"] == "invalid_request_error", error
    assert error["message"] == "messages is required", error
    assert not server.posts
    status, _, body = server.request("POST", mount + "/v1/chat/completions", {
        "messages": [{"role": "user", "content": "mode check"}],
    })
    assert status == 200, (status, body)
    choice, = json.loads(body)["choices"]
    assert choice["message"]["content"] == "hello world" and choice["finish_reason"] == "stop", choice


def assert_ui_routes(server, mount, browser_enabled):
    if not browser_enabled:
        paths = ("/", "/index.html", "/s/example", "/badge-96.png", "/v1/health", "/v1/sidebar")
        for suffix in paths:
            assert_not_exposed(server, mount + suffix)
        if mount:
            assert_not_exposed(server, mount)  # No redirect to a browser index.
        return

    status, headers, body = server.request("GET", mount + "/")
    assert status == 200, (mount, status, body[:200])
    assert headers.get("content-type", "").startswith("text/html"), headers
    assert b"<html" in body.lower(), body[:200]
    status, headers, body = server.request("GET", mount + "/badge-96.png")
    assert status == 200 and headers.get("content-type") == "image/png", (status, headers)
    assert body.startswith(b"\x89PNG\r\n\x1a\n"), body[:16]
    status, _, body = server.request("GET", mount + "/v1/health")
    assert status == 200 and json.loads(body).get("status") == "ok", (status, body)


def main(binary):
    for base in ("/audit", "/"):
        mount = base.rstrip("/")
        for modes in MODES:
            with Scenario(binary, modes=modes, base=base) as server:
                assert_api_routes(server, mount)
                assert_ui_routes(server, mount, "web" in modes)
                assert_not_exposed(server, mount + "/healthz/")
                if mount:
                    for path in ("/healthz", mount + "-other/healthz", mount + "-other/v1/models"):
                        assert_not_exposed(server, path)
                assert len(server.posts) == 1, (modes, base, server.posts)

    # Public health must work without an Authorization header even with bearer on.
    with Scenario(binary, flags=("--auth", "bearer", "--token", "a49-mode-fixture-token")) as server:
        assert_health(server, "/audit")

    print("OK: API-only, web, and web+api route exposure at custom and root mounts")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/term-llm")
    main(sys.argv[1])
