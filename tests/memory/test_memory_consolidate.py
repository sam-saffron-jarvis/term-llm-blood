#!/usr/bin/env python3
"""CLI tests for `term-llm memory consolidate` (default dry-run, --apply, decay preview, flags, secret redaction)."""
import datetime
import http.server
import json
import os
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


class FakeProviderServer:
    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        server_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                with server_ref._lock:
                    idx = len(server_ref.requests)
                    server_ref.requests.append(body)
                resp = server_ref.handler_fn(idx, body)
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    for chunk in resp:
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    payload = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        class ReuseTCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True

        self._httpd = ReuseTCPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


def sse_tool_call(call_id: str, name: str, args_obj: dict) -> list[dict]:
    args_str = json.dumps(args_obj)
    return [
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": call_id,
                                "type": "function",
                                "function": {"name": name, "arguments": args_str},
                            }
                        ],
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 15, "total_tokens": 55},
        },
    ]


def write_config(root: Path, base_url: str, extra_yaml: str = "") -> Path:
    cfg_dir = root / "config" / "term-llm"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = cfg_dir / "config.yaml"
    cfg.write_text(
        f"""default_provider: fake
providers:
  fake:
    type: openai_compatible
    base_url: {base_url}
    api_key: dummy-test-key
    model: fake-model
sessions:
  enabled: true
{extra_yaml}""",
        encoding="utf-8",
    )
    return cfg


def make_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(root)
    env["XDG_CONFIG_HOME"] = str(root / "config")
    env["XDG_DATA_HOME"] = str(root / "data")
    env["XDG_CACHE_HOME"] = str(root / "cache")
    env.pop("TERM_LLM_CONFIG", None)
    env.pop("TERM_LLM_MEMORY_DB", None)
    return env


def run_cli(binary: str, root: Path, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        [binary] + args,
        env=make_env(root),
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def utc_iso(delta_days: float = 0.0, delta_hours: float = 0.0) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=delta_days, hours=delta_hours)
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_consolidate_dry_run_apply_and_decay_preview(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mem_db = root / "memory.db"
        recent_path = root / "config" / "term-llm" / "agents" / "jarvis" / "memory" / "recent.md"

        def handler(idx, body):
            return sse_tool_call(
                f"c{idx}",
                "edit_recent_memory",
                {"edits": [{"op": "add", "section": "Active work", "text": "Shipping consolidate", "source": 1}]},
            )

        srv = FakeProviderServer(handler)
        try:
            write_config(root, srv.base_url(), 'memory: {secrets: {patterns: ["CORP-[0-9]{4}"]}}\n')

            # Seed one fresh fragment and one very old (200d) fragment whose preview decay score < 0.05.
            r1 = run_cli(
                binary, root,
                ["memory", "fragments", "add", "--db", str(mem_db), "--agent", "jarvis",
                 "fragments/fresh.md", "--content", "Shipping consolidate (naïve café, CORP-9876)."],
            )
            assert r1.returncode == 0, r1.stderr
            r2 = run_cli(
                binary, root,
                ["memory", "fragments", "add", "--db", str(mem_db), "--agent", "jarvis",
                 "fragments/stale.md", "--content", "Ancient fact from 200 days ago."],
            )
            assert r2.returncode == 0, r2.stderr

            conn = sqlite3.connect(str(mem_db))
            conn.execute(
                "UPDATE memory_fragments SET updated_at = ?, created_at = ?, accessed_at = NULL, decay_score = 1.0 WHERE path = 'fragments/stale.md'",
                (utc_iso(delta_days=-200), utc_iso(delta_days=-200)),
            )
            conn.execute(
                "UPDATE memory_fragments SET updated_at = ?, created_at = ?, accessed_at = NULL, decay_score = 1.0 WHERE path = 'fragments/fresh.md'",
                (utc_iso(delta_hours=-1), utc_iso(delta_hours=-1)),
            )
            conn.commit()
            conn.close()

            # 1. Invalid flags fail before calling provider.
            for bad_args, expected_err in [
                (["--dry-run", "--apply"], "--dry-run and --apply cannot be used together"),
                (["--half-life", "0"], "--half-life must be > 0"),
                (["--decay-limit", "-1"], "--decay-limit must be >= 0"),
                (["--recent-max-bytes", "10"], "too small"),
            ]:
                res = run_cli(
                    binary, root,
                    ["memory", "consolidate", "--db", str(mem_db), "--agent", "jarvis", "--no-session"] + bad_args,
                )
                assert res.returncode != 0, f"expected error for {bad_args}"
                assert expected_err in res.stderr, f"expected {expected_err!r} in {res.stderr!r}"
            assert len(srv.requests) == 0

            # 2. Default consolidate is dry-run: previews recent.md + decay preview, writes nothing!
            res = run_cli(
                binary, root,
                ["memory", "consolidate", "--db", str(mem_db), "--agent", "jarvis", "--no-session"],
            )
            assert res.returncode == 0, f"dry-run consolidate failed: {res.stderr}\n{res.stdout}"
            assert "consolidate: dry-run (no writes)." in res.stdout, res.stdout
            assert "Shipping consolidate" in res.stdout, res.stdout
            assert "decay preview: 1 fragment(s) would be below 0.05 with half-life 30.0 days" in res.stdout, res.stdout
            assert "lowest preview scores:" in res.stdout, res.stdout
            assert "0.040 current=1.000 fragments/stale.md" in res.stdout, res.stdout
            assert "consolidate: dry-run complete. No files, fragments, or decay scores were modified." in res.stdout, res.stdout
            assert not recent_path.exists(), "default consolidate must not write recent.md"
            # Verify custom pattern redaction reached consolidate prompt!
            prompt0 = srv.requests[0]["messages"][-1]["content"]
            assert "CORP-9876" not in prompt0 and "naïve café" in prompt0 and "[redacted]" in prompt0, prompt0

            # Verify stored decay_score was NOT modified!
            conn = sqlite3.connect(str(mem_db))
            scores = dict(conn.execute("SELECT path, decay_score FROM memory_fragments").fetchall())
            conn.close()
            assert scores["fragments/stale.md"] == 1.0, scores

            # 3. --apply writes recent.md, shows non-destructive decay preview, deletes nothing.
            res = run_cli(
                binary, root,
                ["memory", "consolidate", "--db", str(mem_db), "--agent", "jarvis", "--apply", "--no-session"],
            )
            assert res.returncode == 0, f"apply consolidate failed: {res.stderr}\n{res.stdout}"
            assert "Promoted 1 fragments into recent.md" in res.stdout, res.stdout
            assert "decay preview: 1 fragment(s) would be below 0.05 with half-life 30.0 days" in res.stdout, res.stdout
            assert "consolidate: apply complete (promoted=1). Decay preview was non-destructive; no fragments were deleted." in res.stdout, res.stdout
            assert recent_path.exists() and "Shipping consolidate" in recent_path.read_text(encoding="utf-8")

            # Verify fragments still exist and decay_score untouched.
            conn = sqlite3.connect(str(mem_db))
            rows = conn.execute("SELECT path, decay_score FROM memory_fragments ORDER BY path").fetchall()
            conn.close()
            assert len(rows) == 2 and all(s == 1.0 for _, s in rows), rows

            # 4. --apply --no-decay-preview skips decay preview and reports promoted=0 on idle store.
            before_reqs = len(srv.requests)
            res = run_cli(
                binary, root,
                ["memory", "consolidate", "--db", str(mem_db), "--agent", "jarvis", "--apply", "--no-decay-preview", "--no-session"],
            )
            assert res.returncode == 0, res.stderr
            assert len(srv.requests) == before_reqs, "idle consolidate should make 0 LLM calls"
            assert "decay preview:" not in res.stdout, res.stdout
            assert "consolidate: apply complete (promoted=0). Decay preview skipped; no fragments were deleted." in res.stdout, res.stdout
        finally:
            srv.close()


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else str(Path("./term-llm").resolve())
    test_consolidate_dry_run_apply_and_decay_preview(binary)
    print("ok: test_memory_consolidate")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
