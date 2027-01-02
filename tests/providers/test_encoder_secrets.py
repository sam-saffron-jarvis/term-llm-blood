#!/usr/bin/env python3
"""Anthropic and Gemini provider api_key values never leak into encoded request bodies."""

import http.server
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ANTHROPIC_KEY = "FAKE_ANTHROPIC_ENCODER_KEY_111"
GEMINI_KEY = "FAKE_GEMINI_ENCODER_KEY_222"


def anthropic_sse():
    events = [
        ("message_start", {"type": "message_start", "message": {"id": "m1", "type": "message", "role": "assistant", "model": "claude-sonnet-4-5", "content": [], "usage": {"input_tokens": 3, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ANTHROPIC_OK"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(f"event: {ev}\ndata: {json.dumps(data)}\n\n".encode() for ev, data in events)


def gemini_sse():
    chunk = {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "GEMINI_OK"}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": 5},
    }
    return b"data: " + json.dumps(chunk).encode() + b"\n\n"


def run_provider(binary, kind, model, api_key, sse_bytes, expected_text):
    captured = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            captured.append((self.path, dict(self.headers), raw.decode("utf-8")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(sse_bytes)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / ".config/term-llm"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "config.yaml").write_text(
                f"default_provider: p\n"
                f"providers:\n"
                f"  p:\n"
                f"    type: {kind}\n"
                f"    model: {model}\n"
                f"    base_url: http://127.0.0.1:{srv.server_port}/v1\n"
                f"    api_key: {api_key}\n",
                encoding="utf-8",
            )
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(root),
                "XDG_CONFIG_HOME": str(root / ".config"),
                "XDG_DATA_HOME": str(root / ".local/share"),
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }
            res = subprocess.run(
                [binary, "ask", "--no-session", "--text", "--no-spinner", "hello"],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                timeout=15,
            )
            assert res.returncode == 0 and expected_text in res.stdout, (kind, res.stdout, res.stderr)
            assert len(captured) == 1, (kind, captured)
            _, _, body_text = captured[0]
            assert api_key not in body_text, (kind, body_text)
            assert api_key not in res.stdout, (kind, res.stdout)
            assert api_key not in res.stderr, (kind, res.stderr)
            parsed = json.loads(body_text)
            if kind == "anthropic":
                assert parsed["model"] == model and parsed["stream"] is True, parsed
            else:
                assert parsed["contents"][0]["parts"][0]["text"] == "hello", parsed
    finally:
        srv.shutdown()
        srv.server_close()


def main():
    binary = str(Path(sys.argv[1]).resolve())
    run_provider(binary, "anthropic", "claude-sonnet-4-5", ANTHROPIC_KEY, anthropic_sse(), "ANTHROPIC_OK")
    run_provider(binary, "gemini", "gemini-2.5-pro", GEMINI_KEY, gemini_sse(), "GEMINI_OK")
    print("OK: provider request encoders never leak api_key into wire bodies or output")


if __name__ == "__main__":
    main()
