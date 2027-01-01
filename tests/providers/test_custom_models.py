#!/usr/bin/env python3
"""Local `models -p NAME --json` fixtures on loopback only.

Anthropic (GET /v1/models), Gemini (GET /v1beta/models), and Ollama
(GET /api/tags) each get a separate synthetic server. A command must hit only
its own server and perform no unrelated request. Output is parsed as JSON and
the fixture ids are located anywhere in that JSON without assuming a container
shape. All ids are syntax-safe synthetic names and all keys are fake.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

TIMEOUT = 15

ANTHROPIC_KEY = "fixture-anthropic-key-not-secret"
GEMINI_KEY = "fixture-gemini-key-not-secret"
ANTHROPIC_IDS = ("claude-fixture-alpha", "claude-fixture-beta")
GEMINI_IDS = ("gemini-fixture-alpha", "gemini-fixture-beta")
OLLAMA_IDS = ("fixture-alpha:7b", "fixture-beta:q4")


class LoopbackServer:
    """Record every request and answer only one expected GET path."""

    def __init__(self, expected_path, response):
        self.expected_path = expected_path
        self.response = json.dumps(response).encode("utf-8")
        self.requests = []
        self.errors = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, _format, *args):
                return

            def _record(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(length) if length > 0 else b""
                    target = self.path
                    request = {
                        "method": self.command,
                        "target": target,
                        "path": urlsplit(target).path,
                        "headers": {
                            key.lower(): value for key, value in self.headers.items()
                        },
                        "body": body,
                    }
                    owner.requests.append(request)
                    if self.command == "GET" and request["path"] == owner.expected_path:
                        status = 200
                        payload = owner.response
                    else:
                        status = 404
                        payload = b'{"error":"unexpected fixture request"}'
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except Exception as exc:  # pragma: no cover - fixture diagnostic
                    owner.errors.append(repr(exc))
                    raise

            do_GET = _record
            do_POST = _record
            do_PUT = _record
            do_PATCH = _record
            do_DELETE = _record
            do_HEAD = _record
            do_OPTIONS = _record

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

    @property
    def root(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def json_strings(value):
    """Yield every string (and object key) in arbitrary JSON structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from json_strings(item)


def check(binary):
    anthropic_payload = {
        "data": [
            {
                "id": ANTHROPIC_IDS[0],
                "display_name": "Fixture Alpha",
                "created_at": "2026-01-01T00:00:00Z",
            },
            {
                "id": ANTHROPIC_IDS[1],
                "display_name": "Fixture Beta",
                "created_at": "2026-01-02T00:00:00Z",
            },
        ],
        "has_more": False,
        "last_id": ANTHROPIC_IDS[1],
    }
    gemini_payload = {
        "models": [
            {
                "name": f"models/{model_id}",
                "displayName": f"Fixture {model_id}",
                "supportedGenerationMethods": ["generateContent"],
            }
            for model_id in GEMINI_IDS
        ]
    }
    ollama_payload = {
        "models": [
            {"name": model_id, "model": model_id}
            for model_id in OLLAMA_IDS
        ]
    }

    with tempfile.TemporaryDirectory(prefix="blood-a11-models-") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        xdg = root / "config"
        work = root / "work"
        for directory in (
            home,
            xdg,
            work,
            root / "data",
            root / "state",
            root / "cache",
            root / "tmp",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        config = root / "fixture.yaml"

        with LoopbackServer("/v1/models", anthropic_payload) as anth, \
                LoopbackServer("/v1beta/models", gemini_payload) as gem, \
                LoopbackServer("/api/tags", ollama_payload) as local:
            config.write_text(
                "default_provider: local\n"
                "providers:\n"
                "  anth:\n"
                "    type: anthropic\n"
                f'    model: "{ANTHROPIC_IDS[0]}"\n'
                f'    base_url: "{anth.root}/v1"\n'
                f'    api_key: "{ANTHROPIC_KEY}"\n'
                "  gem:\n"
                "    type: gemini\n"
                f'    model: "{GEMINI_IDS[0]}"\n'
                f'    base_url: "{gem.root}/v1beta"\n'
                f'    api_key: "{GEMINI_KEY}"\n'
                "  local:\n"
                "    type: ollama\n"
                f'    model: "{OLLAMA_IDS[0]}"\n'
                f'    base_url: "{local.root}"\n',
                encoding="utf-8",
            )
            config.chmod(0o600)

            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(xdg),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CACHE_HOME": str(root / "cache"),
                "TMPDIR": str(root / "tmp"),
                "PATH": "/usr/bin:/bin",
                "LC_ALL": "C.UTF-8",
                "TERM": "xterm-256color",
                "NO_COLOR": "1",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            servers = (anth, gem, local)
            cases = (
                ("anthropic", "anth", anth, ANTHROPIC_IDS),
                ("gemini", "gem", gem, GEMINI_IDS),
                ("ollama", "local", local, OLLAMA_IDS),
            )
            completed = []

            for label, name, server, expected_ids in cases:
                proc = subprocess.run(
                    [
                        str(binary),
                        "--config",
                        str(config),
                        "--no-session",
                        "models",
                        "-p",
                        name,
                        "--json",
                    ],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=TIMEOUT,
                    check=False,
                )
                stdout = proc.stdout.decode("utf-8")
                stderr = proc.stderr.decode("utf-8", "replace")
                assert proc.returncode == 0, (
                    label,
                    proc.returncode,
                    stdout,
                    stderr,
                )
                for fake_key in (ANTHROPIC_KEY, GEMINI_KEY):
                    assert fake_key not in stdout + stderr, (label, "leaked fake key")
                payload = json.loads(stdout)
                found = set(json_strings(payload))
                for model_id in expected_ids:
                    assert model_id in found, (
                        label,
                        "missing model id",
                        model_id,
                        payload,
                        stdout,
                    )

                completed.append(server)
                for candidate in servers:
                    assert not candidate.errors, (label, candidate.errors)
                    expected_count = 1 if candidate in completed else 0
                    assert len(candidate.requests) == expected_count, (
                        label,
                        candidate.expected_path,
                        candidate.requests,
                    )
                    for request in candidate.requests:
                        assert request["method"] == "GET", (label, request)
                        assert request["path"] == candidate.expected_path, (
                            label,
                            request,
                        )

                request = server.requests[0]
                if label == "anthropic":
                    assert request["headers"].get("x-api-key") == ANTHROPIC_KEY, (
                        request
                    )
                    assert (
                        request["headers"].get("anthropic-version") == "2023-06-01"
                    ), request
                elif label == "gemini":
                    assert (
                        request["headers"].get("x-goog-api-key") == GEMINI_KEY
                    ), request

            assert sum(len(server.requests) for server in servers) == 3, [
                server.requests for server in servers
            ]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print(
        "OK: local models --json lists Anthropic, Gemini, and Ollama fixture "
        "ids with only expected GET requests"
    )
