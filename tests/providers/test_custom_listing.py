#!/usr/bin/env python3
"""Offline providers/models listing regression: python3 -B tests/providers/test_custom_listing.py /path/to/term-llm."""

import http.server
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


# The 22 Go built-in provider names from internal/providerspec/spec.go.
BUILTINS = [
    "anthropic",
    "openai",
    "chatgpt",
    "grok",
    "gemini",
    "openrouter",
    "xai",
    "venice",
    "nearai",
    "sambanova",
    "obscurify",
    "zen",
    "opencode-go",
    "copilot",
    "claude-bin",
    "grok-bin",
    "cursor-bin",
    "agy-bin",
    "vibe-bin",
    "ollama",
    "vllm",
    "bedrock",
]
SECRET = "A11-FAKE-LISTING-KEY-9f2c"
DISABLED_SECRET = "A11-FAKE-DISABLED-KEY-7b1d"
LISTED_MODELS = ["listed-alpha", "listed-beta"]


def strings(value):
    """Yield every string nested in a JSON value without fixing its shape."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def entry_for(entries, name):
    matches = [
        entry for entry in entries
        if isinstance(entry, dict) and entry.get("name") == name
    ]
    assert len(matches) == 1, (name, entries)
    return matches[0]


def load_json(proc, label):
    assert proc.returncode == 0, (label, proc.returncode, proc.stdout, proc.stderr)
    assert proc.stderr == "", (label, proc.stderr)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"{label}: stdout is not JSON: {proc.stdout!r}") from exc


def forbid_markers(proc, label, extra=()):
    blob = proc.stdout + proc.stderr
    for marker in (SECRET, DISABLED_SECRET, *extra):
        assert marker not in blob, (label, marker)
    return blob


def check(binary):
    requests = []
    requests_lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def record(self):
            with requests_lock:
                requests.append((self.command, self.path, dict(self.headers)))

        def do_GET(self):
            self.record()
            if self.path != "/v1/models":
                body = b'{"error":"unexpected fixture path"}'
                self.send_response(404)
            else:
                body = json.dumps({
                    "object": "list",
                    "data": [
                        {"id": model_id, "object": "model", "owned_by": "fixture"}
                        for model_id in LISTED_MODELS
                    ],
                }).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def reject(self):
            self.record()
            body = b'{"error":"unexpected fixture method"}'
            self.send_response(405)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = reject
        do_PUT = reject
        do_DELETE = reject
        do_PATCH = reject
        do_HEAD = reject
        do_OPTIONS = reject

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="blood-a11-listing-") as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            home.mkdir()
            for name in ("xdg-config", "xdg-data", "xdg-state", "xdg-cache"):
                (root / name).mkdir()
            config = root / "config.yaml"
            base_root = f"http://127.0.0.1:{server.server_port}/v1"
            config.write_text(
                "default_provider: lab\n"
                "providers:\n"
                "  lab:\n"
                "    type: openai_compatible\n"
                "    model: fixture-model\n"
                "    models:\n"
                "      - fixture-model\n"
                "      - fixture-alt\n"
                f'    base_url: "{base_root}"\n'
                f'    api_key: "{SECRET}"\n'
                "  openai:\n"
                "    enabled: false\n"
                f'    api_key: "{DISABLED_SECRET}"\n',
                encoding="utf-8",
            )
            # Deliberately no inherited provider, proxy or host environment.
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(root / "xdg-config"),
                "XDG_DATA_HOME": str(root / "xdg-data"),
                "XDG_STATE_HOME": str(root / "xdg-state"),
                "XDG_CACHE_HOME": str(root / "xdg-cache"),
                "TMPDIR": str(root),
                "PATH": "/usr/bin:/bin",
                "LC_ALL": "C.UTF-8",
                "NO_COLOR": "1",
                "TERM": "dumb",
                "PYTHONDONTWRITEBYTECODE": "1",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }

            def run(*args):
                return subprocess.run(
                    [str(binary), "--config", str(config), *args],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=10,
                    check=False,
                )

            # --builtin --json: exact built-in names and truthful public metadata.
            builtin_proc = run("providers", "--builtin", "--json")
            builtin_entries = load_json(builtin_proc, "providers --builtin --json")
            assert isinstance(builtin_entries, list), builtin_entries
            builtin_names = [entry.get("name") for entry in builtin_entries]
            assert len(builtin_names) == len(BUILTINS), builtin_names
            assert len(set(builtin_names)) == len(BUILTINS), builtin_names
            assert set(builtin_names) == set(BUILTINS), builtin_names
            for entry in builtin_entries:
                assert isinstance(entry, dict), entry
                assert isinstance(entry.get("name"), str) and entry["name"], entry
                assert entry.get("type") == entry["name"], entry
                if "models" in entry:
                    assert isinstance(entry["models"], list), entry
                    assert all(isinstance(model, str) for model in entry["models"]), entry
            assert "lab" not in builtin_names, builtin_names
            assert "openai_compatible" not in builtin_names, builtin_names
            builtin_blob = forbid_markers(builtin_proc, "providers --builtin", (base_root,))
            assert "127.0.0.1" not in builtin_blob, builtin_blob
            assert requests == [], ("providers contacted fixture", requests)

            # All providers: built-ins plus configured custom lab, with the
            # disabled built-in still present and marked unavailable.
            all_proc = run("providers", "--json")
            entries = load_json(all_proc, "providers --json")
            assert isinstance(entries, list), entries
            all_names = [entry.get("name") for entry in entries]
            assert len(all_names) == len(set(all_names)), all_names
            assert sorted(all_names) == sorted(list(BUILTINS) + ["lab"]), all_names
            lab = entry_for(entries, "lab")
            assert lab.get("type") == "openai_compatible", lab
            assert lab.get("configured") is True, lab
            assert lab.get("disabled") is not True, lab
            assert lab.get("enabled", True) is not False, lab
            lab_values = set(strings(lab))
            assert "fixture-model" in lab_values, lab
            assert "fixture-alt" in lab_values, lab
            disabled = entry_for(entries, "openai")
            assert disabled.get("configured", False) is False, disabled
            assert disabled.get("disabled") is True or disabled.get("enabled") is False, disabled
            forbid_markers(all_proc, "providers --json", (base_root,))
            assert requests == [], ("providers contacted fixture", requests)

            # Single-provider lookups return one public object, never the key.
            lab_proc = run("providers", "lab", "--json")
            lab_detail = load_json(lab_proc, "providers lab --json")
            assert isinstance(lab_detail, dict), lab_detail
            assert lab_detail.get("name") == "lab", lab_detail
            assert lab_detail.get("type") == "openai_compatible", lab_detail
            assert lab_detail.get("configured") is True, lab_detail
            assert lab_detail.get("disabled") is not True, lab_detail
            assert lab_detail.get("enabled", True) is not False, lab_detail
            lab_detail_values = set(strings(lab_detail))
            assert "fixture-model" in lab_detail_values, lab_detail
            assert "fixture-alt" in lab_detail_values, lab_detail
            forbid_markers(lab_proc, "providers lab --json", (base_root,))

            off_proc = run("providers", "openai", "--json")
            off_detail = load_json(off_proc, "providers openai --json")
            assert isinstance(off_detail, dict), off_detail
            assert off_detail.get("name") == "openai", off_detail
            assert off_detail.get("configured", False) is False, off_detail
            assert off_detail.get("disabled") is True or off_detail.get("enabled") is False, off_detail
            forbid_markers(off_proc, "providers openai --json", (base_root,))
            assert requests == [], ("providers contacted fixture", requests)

            # models -p lab --json queries the configured API root with GET /models.
            models_proc = run("models", "-p", "lab", "--json")
            models_document = load_json(models_proc, "models -p lab --json")
            assert len(requests) == 1, requests
            method, path, _headers = requests[0]
            assert (method, path) == ("GET", "/v1/models"), requests
            model_values = set(strings(models_document))
            for model_id in LISTED_MODELS:
                assert model_id in model_values, (model_id, models_document)
            forbid_markers(models_proc, "models -p lab --json", (base_root,))

            # Unsupported provider names fail clearly and never open a socket.
            bad_provider = run("providers", "not-a-registered-provider", "--json")
            assert bad_provider.returncode != 0, bad_provider
            bad_provider_text = (bad_provider.stdout + bad_provider.stderr).lower()
            assert re.search(
                r"not found|unknown|unsupported|invalid|not configured|not enabled|"
                r"not available|unavailable|no such",
                bad_provider_text,
            ), bad_provider
            forbid_markers(bad_provider, "providers unknown", (base_root,))
            assert len(requests) == 1, ("providers unknown contacted fixture", requests)

            bad_models = run("models", "-p", "not-a-registered-provider", "--json")
            assert bad_models.returncode != 0, bad_models
            bad_models_text = (bad_models.stdout + bad_models.stderr).lower()
            assert re.search(
                r"not found|unknown|unsupported|invalid|not configured|not enabled|"
                r"not available|unavailable|no such",
                bad_models_text,
            ), bad_models
            forbid_markers(bad_models, "models unknown", (base_root,))
            assert len(requests) == 1, ("models unknown contacted fixture", requests)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: providers --builtin --json names exact; custom/disabled metadata secret-free; by-name; models GET /v1/models")
