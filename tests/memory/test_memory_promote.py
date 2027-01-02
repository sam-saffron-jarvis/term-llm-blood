#!/usr/bin/env python3
"""CLI tests for `term-llm memory promote` and `memory mine --promote=always`."""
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


def sse_text(text: str) -> list[dict]:
    return [
        {
            "id": "chatcmpl-2",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
        },
        {
            "id": "chatcmpl-2",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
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


def utc_iso(delta_hours: float = 0.0) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=delta_hours)
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_fragment_via_cli(binary: str, root: Path, mem_db: Path, agent: str, path: str, content: str) -> None:
    res = run_cli(
        binary, root,
        ["memory", "fragments", "add", "--db", str(mem_db), "--agent", agent, path, "--content", content],
    )
    assert res.returncode == 0, f"add fragment failed: {res.stderr}\n{res.stdout}"


def set_fragment_updated_at(mem_db: Path, path: str, ts: str) -> None:
    conn = sqlite3.connect(str(mem_db))
    conn.execute("UPDATE memory_fragments SET updated_at = ?, created_at = ? WHERE path = ?", (ts, ts, path))
    conn.commit()
    conn.close()


def test_promote_empty_dry_run_real_and_since_backlog(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mem_db = root / "memory.db"
        recent_path = root / "config" / "term-llm" / "agents" / "jarvis" / "memory" / "recent.md"

        def handler(idx, body):
            prompt = body["messages"][-1]["content"]
            edits = []
            if "fragments/recent.md" in prompt:
                edits.append({"op": "add", "section": "Active work", "text": "Deploying release v2", "source": 1})
            if "fragments/older.md" in prompt:
                edits.append({"op": "add", "section": "Rules and preferences", "text": "Keep deploys reversible", "source": 1})
            return sse_tool_call(f"c{idx}", "edit_recent_memory", {"edits": edits})

        srv = FakeProviderServer(handler)
        try:
            write_config(
                root,
                srv.base_url(),
                'memory:\n  exclude_paths:\n    - "private/**"\n  secrets:\n    patterns: ["CORP-[0-9]{4}"]\n',
            )

            # 1. Empty store -> Nothing to promote, 0 provider calls.
            res = run_cli(binary, root, ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--no-session"])
            assert res.returncode == 0, res.stderr
            assert "Nothing to promote: no changed fragments." in res.stdout, res.stdout
            assert len(srv.requests) == 0

            # 2. Seed two fragments (older = 5h ago, recent = 30m ago) plus an excluded private fragment.
            add_fragment_via_cli(binary, root, mem_db, "jarvis", "fragments/older.md", "Keep deploys reversible.")
            add_fragment_via_cli(binary, root, mem_db, "jarvis", "fragments/recent.md", "Deploying release v2 (naïve café, ticket CORP-9876).")
            add_fragment_via_cli(binary, root, mem_db, "jarvis", "private/secret.md", "Excluded private note.")
            set_fragment_updated_at(mem_db, "fragments/older.md", utc_iso(-5))
            set_fragment_updated_at(mem_db, "fragments/recent.md", utc_iso(-0.5))
            set_fragment_updated_at(mem_db, "private/secret.md", utc_iso(-0.2))

            # 3. Dry run with --since 2h: previews only recent.md (not private, not older), writes nothing.
            res = run_cli(
                binary, root,
                ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--since", "2h", "--dry-run", "--no-session"],
            )
            assert res.returncode == 0, res.stderr
            assert "Deploying release v2" in res.stdout, res.stdout
            assert not recent_path.exists()
            prompt0 = srv.requests[0]["messages"][-1]["content"]
            assert "private/secret.md" not in prompt0, "excluded path leaked to prompt"
            assert "CORP-9876" not in prompt0, f"custom pattern leaked to promote prompt: {prompt0}"
            assert "naïve café" in prompt0 and "[redacted]" in prompt0, prompt0

            # 4. Real run with --since 2h: promotes recent.md, but because older.md is in backlog
            #    before cutoff, last_promoted_at_jarvis must NOT advance!
            res = run_cli(
                binary, root,
                ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--since", "2h", "--no-session"],
            )
            assert res.returncode == 0, res.stderr
            assert "Promoted 1 fragments into recent.md" in res.stdout, res.stdout
            assert recent_path.exists()
            assert "Deploying release v2" in recent_path.read_text(encoding="utf-8")

            conn = sqlite3.connect(str(mem_db))
            row = conn.execute("SELECT value FROM memory_meta WHERE key = 'last_promoted_at_jarvis'").fetchone()
            conn.close()
            assert row is None, f"narrow --since with backlog must not advance last_promoted_at_jarvis: {row}"

            # 5. Full promote without --since now sees both fragments and advances last_promoted_at_jarvis.
            res = run_cli(
                binary, root,
                ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--no-session"],
            )
            assert res.returncode == 0, res.stderr
            assert "Promoted 2 fragments into recent.md" in res.stdout, res.stdout
            assert "Keep deploys reversible" in recent_path.read_text(encoding="utf-8")

            conn = sqlite3.connect(str(mem_db))
            row = conn.execute("SELECT value FROM memory_meta WHERE key = 'last_promoted_at_jarvis'").fetchone()
            conn.close()
            assert row is not None and row[0], "last_promoted_at_jarvis should be set after full promote"

            # 6. Idle promote makes 0 requests and prints Nothing to promote.
            before = len(srv.requests)
            res = run_cli(
                binary, root,
                ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--no-session"],
            )
            assert res.returncode == 0, res.stderr
            assert "Nothing to promote: no changed fragments." in res.stdout, res.stdout
            assert len(srv.requests) == before

            # 7. Tiny --recent-max-bytes rejected before provider call.
            res = run_cli(
                binary, root,
                ["memory", "promote", "--db", str(mem_db), "--agent", "jarvis", "--recent-max-bytes", "10", "--no-session"],
            )
            assert res.returncode != 0
            assert "too small" in res.stderr, res.stderr
        finally:
            srv.close()


def test_mine_with_promote_always(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mem_db = root / "memory.db"
        sess_db = root / "sessions.db"
        recent_path = root / "config" / "term-llm" / "agents" / "alpha" / "memory" / "recent.md"

        conn = sqlite3.connect(str(sess_db))
        conn.executescript(
            """
            CREATE TABLE schema_version (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
            INSERT INTO schema_version VALUES(1, 87);
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, number INTEGER, name TEXT, summary TEXT,
                provider TEXT NOT NULL DEFAULT 'fake', provider_key TEXT DEFAULT 'fake',
                model TEXT NOT NULL DEFAULT 'fake-model', mode TEXT DEFAULT 'chat',
                agent TEXT DEFAULT '', cwd TEXT DEFAULT '',
                created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL,
                archived BOOLEAN DEFAULT 0, pinned BOOLEAN DEFAULT 0,
                parent_id TEXT, is_subagent BOOLEAN DEFAULT 0, search BOOLEAN DEFAULT 0,
                tools TEXT DEFAULT '', mcp TEXT DEFAULT '',
                user_turns INTEGER DEFAULT 0, llm_turns INTEGER DEFAULT 0,
                tool_calls INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0,
                cached_input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
                last_total_tokens INTEGER DEFAULT 0, last_message_count INTEGER DEFAULT 0,
                message_count INTEGER DEFAULT 0, status TEXT DEFAULT 'complete', tags TEXT DEFAULT ''
            );
            CREATE INDEX idx_sessions_number ON sessions(number DESC);
            CREATE INDEX idx_sessions_updated_at ON sessions(updated_at DESC);
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                role TEXT NOT NULL, parts TEXT NOT NULL DEFAULT '[]', text_content TEXT,
                duration_ms INTEGER DEFAULT 0, turn_index INTEGER DEFAULT 0,
                created_at TIMESTAMP NOT NULL, sequence INTEGER NOT NULL, compaction_tail BOOLEAN DEFAULT 0
            );
            CREATE INDEX idx_messages_session_id ON messages(session_id, sequence);
            """
        )
        t = utc_iso(-1)
        conn.execute(
            "INSERT INTO sessions(id, number, name, summary, agent, status, created_at, updated_at, message_count) VALUES('s1', 1, 'setup', 'setup', 'alpha', 'complete', ?, ?, 2)",
            (t, t),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, text_content, created_at, sequence) VALUES('s1', 'user', 'Prefer ripgrep over grep.', ?, 0)",
            (t,),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, text_content, created_at, sequence) VALUES('s1', 'assistant', 'Noted, will use ripgrep.', ?, 1)",
            (t,),
        )
        conn.commit()
        conn.close()

        def handler(idx, body):
            tools = [t["function"]["name"] for t in body.get("tools", [])]
            if "memory_create_fragment" in tools:
                if idx == 0:
                    return sse_tool_call(
                        "m1",
                        "memory_create_fragment",
                        {"path": "fragments/prefs.md", "content": "Prefer ripgrep over grep."},
                    )
                return sse_text("Done extracting.")
            if "edit_recent_memory" in tools:
                return sse_tool_call(
                    "p1",
                    "edit_recent_memory",
                    {"edits": [{"op": "add", "section": "Rules and preferences", "text": "Prefer ripgrep over grep", "source": 1}]},
                )
            return sse_text("ok")

        srv = FakeProviderServer(handler)
        try:
            write_config(root, srv.base_url())
            res = run_cli(
                binary, root,
                [
                    "memory", "mine",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "alpha",
                    "--embed=false",
                    "--promote=always",
                ],
            )
            assert res.returncode == 0, f"mine --promote=always failed: {res.stderr}\n{res.stdout}"
            assert "Promoted 1 fragments into recent.md" in res.stdout, res.stdout
            assert recent_path.exists(), "mine --promote=always did not write recent.md"
            assert "Prefer ripgrep over grep" in recent_path.read_text(encoding="utf-8")
        finally:
            srv.close()


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else str(Path("./term-llm").resolve())
    test_promote_empty_dry_run_real_and_since_backlog(binary)
    test_mine_with_promote_always(binary)
    print("ok: test_memory_promote")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
