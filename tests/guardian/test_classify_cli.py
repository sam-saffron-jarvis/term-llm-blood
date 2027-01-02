#!/usr/bin/env python3
"""End-to-end tests for `term-llm classify` against local fake TypeSafe and proxy servers."""

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading


# Minimal valid 1x1 PNG bytes.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class FakeClassifyServer:
    def __init__(self):
        self.requests = []
        self.handler_fn = None
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                parent.requests.append(("GET", self.path, dict(self.headers), b""))
                if parent.handler_fn is not None:
                    code, body = parent.handler_fn("GET", self.path, self.headers, b"")
                else:
                    code, body = 404, b'{"error":"not found"}'
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                parent.requests.append(("POST", self.path, dict(self.headers), raw))
                if parent.handler_fn is not None:
                    code, body = parent.handler_fn("POST", self.path, self.headers, raw)
                else:
                    code, body = 500, b'{"error":"no handler"}'
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def make_env(root: Path):
    env = {"LANG": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}
    for name in (
        "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
    ):
        d = root / name.lower()
        d.mkdir(mode=0o700, exist_ok=True)
        env[name] = str(d)
    return env


def run_cli(binary: Path, root: Path, env: dict, *args, stdin_bytes=None):
    return subprocess.run(
        [str(binary), *args],
        cwd=root,
        env=env,
        input=stdin_bytes,
        stdin=subprocess.DEVNULL if stdin_bytes is None else None,
        capture_output=True,
        timeout=15,
    )


def default_handler(method, path, headers, raw):
    assert headers.get("Authorization") == "Bearer test-classify-key", headers
    assert path == "/v1/systemone", path
    req = json.loads(raw.decode("utf-8"))
    answers = {}
    for qid, q in req["questions"].items():
        qtype = q["type"]
        if qtype == "noul":
            answers[qid] = {"type": "noul", "noul": 0.875, "confidence": 0.9}
        elif qtype == "choice":
            choice = sorted(q["criteria"].keys())[0]
            answers[qid] = {
                "type": "choice",
                "choice": choice,
                "confidence": 0.95,
                "probabilities": {choice: 0.95},
            }
        elif qtype == "score":
            answers[qid] = {"type": "score", "score": 1.5, "confidence": 0.8}
    body = json.dumps({"model": req["model"], "answers": answers}, separators=(",", ":")).encode("utf-8")
    return 200, body


def check(binary: Path, root: Path):
    env = make_env(root)
    srv = FakeClassifyServer()
    srv2 = FakeClassifyServer()
    srv.handler_fn = default_handler
    srv2.handler_fn = default_handler

    try:
        cfg_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = cfg_dir / "config.yaml"
        cfg_path.write_text(
            "classify:\n"
            "  default_provider: typesafe\n"
            "  providers:\n"
            "    typesafe:\n"
            "      type: typesafe\n"
            f"      base_url: {srv.url}\n"
            "      api_key: test-classify-key\n"
            "      model: jev-test\n"
            "    inline_img:\n"
            "      type: typesafe\n"
            f"      base_url: {srv.url}\n"
            "      api_key: test-classify-key\n"
            "      images: inline\n",
            encoding="utf-8",
        )
        cfg_path.chmod(0o600)

        # 1. Help text and flags.
        hp = run_cli(binary, root, env, "classify", "--help")
        assert hp.returncode == 0, hp.stderr
        ht = hp.stdout.decode("utf-8")
        for tok in ("--questions", "--type", "--question", "--option", "--level", "--image", "--format", "--pretty-print", "--base-url", "models"):
            assert tok in ht, (tok, ht)

        # 2. Inline noul + --format value.
        p = run_cli(
            binary, root, env, "classify", "Production is down",
            "--type", "noul", "--question", "Is this urgent?",
            "--true-description", "Outage", "--false-description", "Fine",
            "--format", "value",
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        assert p.stdout.decode("utf-8") == "0.875\n", p.stdout
        sent = json.loads(srv.requests[-1][3].decode("utf-8"))
        assert sent["state"] == "Production is down"
        assert sent["model"] == "jev-test"
        assert sent["questions"]["result"]["criteria"] == {"false": "Fine", "true": "Outage"}

        # 3. Inline choice + --pretty-print + --output (0600 file).
        out_file = root / "out.json"
        p = run_cli(
            binary, root, env, "classify", "Ice cream",
            "--type", "choice", "--question", "Mood?",
            "--option", "happy=Smiling", "--option", "sad",
            "--pretty-print", "-o", str(out_file),
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        assert p.stdout == b"", p.stdout
        assert (stat.S_IMODE(out_file.stat().st_mode)) == 0o600
        out_text = out_file.read_text(encoding="utf-8")
        assert "\n  \"model\": \"jev-test\"" in out_text, out_text
        parsed = json.loads(out_text)
        assert parsed["answers"]["result"]["choice"] == "happy"

        # 4. YAML --questions file (wrapped {questions: ...}) + --state-json + --format table.
        qfile = root / "checks.yaml"
        qfile.write_text(
            "questions:\n"
            "  severity:\n"
            "    type: score\n"
            "    instructions: Rate severity\n"
            "    criteria:\n"
            "      - low\n"
            "      - medium\n"
            "      - high\n"
            "  urgent:\n"
            "    type: noul\n"
            "    instructions: Urgent?\n",
            encoding="utf-8",
        )
        sfile = root / "event.json"
        sfile.write_text('{"service":"checkout","errors":42}', encoding="utf-8")
        p = run_cli(
            binary, root, env, "classify", "--state-json", "-f", str(sfile),
            "-q", str(qfile), "--format", "table",
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        tbl = p.stdout.decode("utf-8")
        assert tbl.startswith("ANSWER")
        assert "severity" in tbl and "score" in tbl and "1.5" in tbl
        assert "urgent" in tbl and "noul" in tbl and "0.875" in tbl
        sent = json.loads(srv.requests[-1][3].decode("utf-8"))
        assert sent["state"] == {"service": "checkout", "errors": 42}

        # 5. Multiple questions with --format value requires --answer, succeeds with --answer.
        p_err = run_cli(binary, root, env, "classify", "hi", "-q", str(qfile), "--format", "value")
        assert p_err.returncode != 0
        assert "--answer" in p_err.stderr.decode("utf-8")

        p_ok = run_cli(binary, root, env, "classify", "hi", "-q", str(qfile), "--format", "value", "--answer", "severity")
        assert p_ok.returncode == 0, p_ok.stderr.decode("utf-8")
        assert p_ok.stdout.decode("utf-8") == "1.5\n"

        # 6. Stdin state auto-detection + --base-url override hitting srv2.
        before_srv2 = len(srv2.requests)
        p = run_cli(
            binary, root, env, "classify", "--base-url", srv2.url,
            "--type", "noul", "--question", "From stdin?", "--format", "value",
            stdin_bytes=b"piped log line",
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        assert len(srv2.requests) == before_srv2 + 1
        assert json.loads(srv2.requests[-1][3].decode("utf-8"))["state"] == "piped log line"

        # 7. --image file (assets mode & inline mode) + image-only request.
        img_file = root / "dot.png"
        img_file.write_bytes(PNG_BYTES)
        p = run_cli(
            binary, root, env, "classify", "--image", str(img_file),
            "--type", "noul", "--question", "Damaged?", "--format", "value",
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        sent = json.loads(srv.requests[-1][3].decode("utf-8"))
        assert "assets" in sent and len(sent["assets"]) == 1
        ref = next(iter(sent["assets"].keys()))
        assert sent["state"] == ref
        assert sent["assets"][ref]["format"] == "png"

        p = run_cli(
            binary, root, env, "classify", "-p", "inline_img",
            "--image", str(img_file),
            "--type", "noul", "--question", "Damaged?", "--format", "value",
        )
        assert p.returncode == 0, p.stderr.decode("utf-8")
        sent = json.loads(srv.requests[-1][3].decode("utf-8"))
        assert sent["state"] == ""
        assert sent["images"][0].startswith("data:image/png;base64,")

        # 8. Validation failures (must fail before contacting server).
        before = len(srv.requests)
        for bad_args in (
            ("classify",),
            ("classify", "text"),
            ("classify", "text", "--type", "noul", "--question", "q", "--format", "xml"),
            ("classify", "text", "--type", "noul", "--question", "q", "--format", "table", "--pretty-print"),
            ("classify", "text", "--type", "noul", "--question", "q", "--answer", "result"),
            ("classify", "text", "--type", "noul", "--question", "q", "--image", "https://example.com/a.png"),
            ("classify", "text", "--type", "noul", "--question", "q", "--image", "-"),
            ("classify", "text", "--type", "score", "--question", "q", "--level", "only-one"),
            ("classify", "not-json", "--state-json", "--type", "noul", "--question", "q"),
            ("classify", "models", "--format", "value"),
        ):
            bp = run_cli(binary, root, env, *bad_args)
            assert bp.returncode != 0, (bad_args, bp)
        assert len(srv.requests) == before, "validation error must not send HTTP request"

        # 9. Proxied classification discovery + /v1/systemone against fake proxy.
        proxy_srv = FakeClassifyServer()
        try:
            def proxy_handler(method, path, headers, raw):
                assert headers.get("Authorization") == "Bearer test-proxy-token-1234567890", headers
                if method == "GET" and path == "/_proxy/client/v2/providers":
                    disc = {
                        "providers": [{
                            "id": "typesafe",
                            "family": "classification",
                            "routes": [{
                                "name": "default",
                                "profile": "typesafe",
                                "local_prefix": "/p/typesafe/",
                            }],
                        }],
                        "defaults": {"classify": {"provider": "typesafe", "route": "default"}},
                    }
                    return 200, json.dumps(disc).encode("utf-8")
                if method == "POST" and path == "/p/typesafe/v1/systemone":
                    req = json.loads(raw.decode("utf-8"))
                    return 200, json.dumps({
                        "model": req["model"],
                        "answers": {"result": {"type": "noul", "noul": 0.25}},
                    }).encode("utf-8")
                return 404, b'{"error":"bad path"}'

            proxy_srv.handler_fn = proxy_handler
            proxy_cfg = root / "proxy_config.yaml"
            proxy_cfg.write_text(
                "proxy:\n"
                f"  url: {proxy_srv.url}\n"
                "  token: test-proxy-token-1234567890\n",
                encoding="utf-8",
            )
            proxy_cfg.chmod(0o600)
            p = run_cli(
                binary, root, env, "--config", str(proxy_cfg),
                "classify", "proxied state", "--type", "noul", "--question", "ok?", "--format", "value",
            )
            assert p.returncode == 0, p.stderr.decode("utf-8")
            assert p.stdout.decode("utf-8") == "0.25\n"
        finally:
            proxy_srv.close()
    finally:
        srv.close()
        srv2.close()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="classify-cli-") as tmp:
        check(Path(sys.argv[1]), Path(tmp))
    print("OK: classify CLI (choice/score/noul, YAML questions, images, base-url, proxy)")
