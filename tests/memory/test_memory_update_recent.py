#!/usr/bin/env python3
"""CLI tests for `term-llm memory update-recent`: evidence, lock, atomic replace, backup, verify, safety, fencing."""
import datetime
import fcntl
import http.server
import json
import os
import socketserver
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def make_sessions_db(path: Path, sessions: list[dict], messages: list[dict], current_session: str = "") -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_version (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
        INSERT OR IGNORE INTO schema_version(id, version) VALUES (1, 87);
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            number INTEGER,
            name TEXT DEFAULT '',
            summary TEXT DEFAULT '',
            agent TEXT DEFAULT '',
            status TEXT DEFAULT 'complete',
            mode TEXT DEFAULT 'chat',
            origin TEXT DEFAULT 'tui',
            provider TEXT DEFAULT 'fake',
            provider_key TEXT DEFAULT 'fake',
            model TEXT DEFAULT 'fake-model',
            cwd TEXT DEFAULT '',
            tools TEXT DEFAULT '',
            mcp TEXT DEFAULT '',
            tags TEXT DEFAULT '',
            parent_id TEXT DEFAULT '',
            is_subagent INTEGER DEFAULT 0,
            search INTEGER DEFAULT 0,
            user_turns INTEGER DEFAULT 0,
            llm_turns INTEGER DEFAULT 0,
            message_count INTEGER DEFAULT 0,
            last_total_tokens INTEGER DEFAULT 0,
            last_message_count INTEGER DEFAULT 0,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            cached_input_tokens INTEGER DEFAULT 0,
            cache_write_tokens INTEGER DEFAULT 0,
            tool_calls INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            pin_order INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_number ON sessions(number DESC);
        CREATE INDEX IF NOT EXISTS idx_sessions_updated_at ON sessions(updated_at DESC);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            role TEXT NOT NULL,
            text_content TEXT DEFAULT '',
            parts TEXT DEFAULT '[]',
            duration_ms INTEGER DEFAULT 0,
            turn_index INTEGER DEFAULT 0,
            compaction_tail INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, sequence);
        """
    )
    if current_session:
        conn.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES ('current_session', ?)", (current_session,))
    for s in sessions:
        conn.execute(
            """
            INSERT INTO sessions(id, number, name, summary, agent, status, mode, origin, tags, is_subagent, message_count, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s["id"],
                s.get("number", 1),
                s.get("name", ""),
                s.get("summary", ""),
                s.get("agent", "jarvis"),
                s.get("status", "complete"),
                s.get("mode", "chat"),
                s.get("origin", "tui"),
                s.get("tags", ""),
                1 if s.get("is_subagent") else 0,
                s.get("message_count", 0),
                s.get("created_at", "2027-01-01T10:00:00Z"),
                s.get("updated_at", "2027-01-01T10:05:00Z"),
            ),
        )
    for m in messages:
        conn.execute(
            """
            INSERT INTO messages(session_id, sequence, role, text_content, parts, compaction_tail, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                m["session_id"],
                m["sequence"],
                m["role"],
                m.get("text", ""),
                json.dumps(m.get("parts", [])),
                0,
                m.get("created_at", "2027-01-01T10:01:00Z"),
            ),
        )
    conn.commit()
    conn.close()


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
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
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


def utc_iso(delta_hours: float = 0.0, delta_days: int = 0) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=delta_days, hours=delta_hours)
    return dt.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_day(delta_days: int = 0) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=delta_days)
    return dt.strftime("%Y-%m-%d")


def test_basic_dry_run_and_idle_idempotency(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / "sessions.db"
        mem_db = root / "memory.db"
        recent_path = root / "recent.md"

        t1 = utc_iso(delta_hours=-2)
        t2 = utc_iso(delta_hours=-1)
        make_sessions_db(
            sess_db,
            [{"id": "s1", "number": 1, "agent": "jarvis", "status": "complete", "name": "Deploy prep", "updated_at": t2}],
            [
                {"session_id": "s1", "sequence": 0, "role": "user", "text": "Always run make layout before submitting (naïve café).", "created_at": t1},
                {"session_id": "s1", "sequence": 1, "role": "assistant", "text": "Got it, ticket CORP-9876 and token sk-testsecret1234567890 must stay out of memory.", "created_at": t2},
            ],
        )

        def handler(idx, body):
            return sse_tool_call(
                "c1",
                "edit_recent_memory",
                {
                    "edits": [
                        {"op": "add", "section": "Rules and preferences", "text": "Always run make layout before submitting", "source": 1},
                        {"op": "add", "section": "Active work", "text": "Leaked key sk-secretvalue12345678", "source": 2},
                        {"op": "add", "section": "Active work", "text": "Leaked ticket CORP-1234", "source": 2},
                    ]
                },
            )

        srv = FakeProviderServer(handler)
        try:
            write_config(root, srv.base_url(), 'memory: {secrets: {patterns: ["CORP-[0-9]{4}"]}}\n')

            # 1. Dry run previews output, touches neither recent.md nor DB checkpoints.
            res = run_cli(
                binary,
                root,
                [
                    "memory", "update-recent",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "jarvis",
                    "-f", str(recent_path),
                    "--dry-run",
                ],
            )
            assert res.returncode == 0, f"dry-run failed: {res.stderr}\n{res.stdout}"
            assert "## Current state (" in res.stdout, res.stdout
            assert "Always run make layout before submitting" in res.stdout, res.stdout
            assert "sk-secretvalue" not in res.stdout, res.stdout
            assert "CORP-1234" not in res.stdout, res.stdout
            assert "secret:provider-key=1" in res.stderr, res.stderr
            assert "secret:pattern #1=1" in res.stderr, res.stderr
            assert not recent_path.exists(), "dry-run must not create recent.md"
            # Verify raw secret AND custom owner pattern were redacted before reaching the provider.
            user_msg = srv.requests[0]["messages"][-1]["content"]
            assert "sk-testsecret1234567890" not in user_msg, f"secret leaked to prompt: {user_msg}"
            assert "CORP-9876" not in user_msg, f"custom pattern leaked to prompt: {user_msg}"
            assert "naïve café" in user_msg, user_msg
            assert "[redacted]" in user_msg, user_msg

            # 2. Real run writes recent.md with private 0600 permissions and advances checkpoints.
            res = run_cli(
                binary,
                root,
                [
                    "memory", "update-recent",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "jarvis",
                    "-f", str(recent_path),
                ],
            )
            assert res.returncode == 0, f"real run failed: {res.stderr}\n{res.stdout}"
            assert recent_path.exists(), "recent.md was not created"
            mode = stat.S_IMODE(recent_path.stat().st_mode)
            assert mode == 0o600, f"expected 0600 for new recent.md, got {oct(mode)}"
            content = recent_path.read_text(encoding="utf-8")
            assert "### Rules and preferences" in content, content
            assert f"- Always run make layout before submitting [{utc_day()}]" in content or "Always run make layout before submitting [" in content, content
            assert "sk-secretvalue" not in content, content

            conn = sqlite3.connect(str(mem_db))
            meta = dict(conn.execute("SELECT key, value FROM memory_meta").fetchall())
            conn.close()
            assert meta.get("update_recent_offset_s1") == "2", f"unexpected meta: {meta}"
            assert "update_recent_exhausted_at_jarvis" in meta, f"missing exhausted meta: {meta}"

            # 3. Second run with no new sessions makes zero LLM requests.
            before_reqs = len(srv.requests)
            res = run_cli(
                binary,
                root,
                [
                    "memory", "update-recent",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "jarvis",
                    "-f", str(recent_path),
                ],
            )
            assert res.returncode == 0, f"idle run failed: {res.stderr}"
            assert len(srv.requests) == before_reqs, f"idle run should make 0 requests, got {len(srv.requests) - before_reqs}"
        finally:
            srv.close()


def test_lock_permissions_symlink_backup_and_verify(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / "sessions.db"
        mem_db = root / "memory.db"

        target_dir = root / "real"
        target_dir.mkdir()
        target_file = target_dir / "recent.md"
        # Unmanaged freeform file with 0640 permissions.
        target_file.write_text("Custom freeform notes:\nRemember to renew TLS cert on host-alpha.\n", encoding="utf-8")
        os.chmod(target_file, 0o640)
        link_file = root / "recent-link.md"
        os.symlink(target_file, link_file)

        t1 = utc_iso(delta_hours=-1)
        make_sessions_db(
            sess_db,
            [{"id": "s1", "number": 1, "agent": "jarvis", "status": "complete", "updated_at": t1}],
            [{"session_id": "s1", "sequence": 0, "role": "user", "text": "host-alpha cert expires next week", "created_at": t1}],
        )

        # Acquire lock on canonical target_file.lock before launching CLI, release after 0.6s.
        lock_path = target_dir / "recent.md.lock"
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        provider_called_at = []

        def handler(idx, body):
            provider_called_at.append(time.monotonic())
            return sse_tool_call(
                "c1",
                "edit_recent_memory",
                {
                    "edits": [
                        {"op": "add", "section": "Infrastructure and quirks", "text": "Renew TLS cert on host-alpha", "source": 1},
                    ]
                },
            )

        srv = FakeProviderServer(handler)
        try:
            write_config(root, srv.base_url())

            start = time.monotonic()
            proc = subprocess.Popen(
                [
                    binary, "memory", "update-recent",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "jarvis",
                    "-f", str(link_file),
                ],
                env=make_env(root),
                cwd=str(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(0.5)
            # While lock is held, provider must NOT have been called yet!
            assert len(provider_called_at) == 0, "update-recent bypassed recent.md.lock!"
            release_time = time.monotonic()
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

            stdout, stderr = proc.communicate(timeout=30)
            assert proc.returncode == 0, f"locked run failed: {stderr}\n{stdout}"
            assert len(provider_called_at) == 1 and provider_called_at[0] >= release_time - 0.05
            # Symlink must still be a symlink; target updated with preserved 0640 permissions!
            assert link_file.is_symlink(), "symlink was overwritten instead of canonicalized!"
            assert stat.S_IMODE(target_file.stat().st_mode) == 0o640, f"permissions changed: {oct(stat.S_IMODE(target_file.stat().st_mode))}"
            assert "Renew TLS cert on host-alpha" in target_file.read_text(encoding="utf-8")
            # Backup of unmanaged file must exist with 0600 permissions and original text.
            bak = target_dir / "recent.md.bak"
            assert bak.exists(), "backup recent.md.bak was not created for unmanaged file"
            assert stat.S_IMODE(bak.stat().st_mode) == 0o600, f"backup perm: {oct(stat.S_IMODE(bak.stat().st_mode))}"
            assert "Custom freeform notes:" in bak.read_text(encoding="utf-8")
            # No leftover temp files.
            leftovers = [p.name for p in target_dir.iterdir() if p.name.endswith(".tmp")]
            assert not leftovers, f"leftover temp files: {leftovers}"
        finally:
            srv.close()

        # Now test mid-run modification detection (verify veto before atomic replace).
        t2 = utc_iso(delta_hours=0)
        conn = sqlite3.connect(str(sess_db))
        conn.execute(
            "INSERT INTO sessions(id, number, agent, status, updated_at) VALUES ('s2', 2, 'jarvis', 'complete', ?)",
            (t2,),
        )
        conn.execute(
            "INSERT INTO messages(session_id, sequence, role, text_content, created_at) VALUES ('s2', 0, 'user', 'New update during concurrent edit', ?)",
            (t2,),
        )
        conn.commit()
        conn.close()

        def mutate_during_call(idx, body):
            # Simulate an external editor modifying target_file while the model responds.
            target_file.write_text(
                "## Current state (2027-01-02 00:00Z)\n\n### Rules and preferences\n\n- Hand edited mid-run [2027-01-02]\n",
                encoding="utf-8",
            )
            return sse_tool_call(
                "c2",
                "edit_recent_memory",
                {"edits": [{"op": "add", "section": "Active work", "text": "Should be vetoed", "source": 1}]},
            )

        srv2 = FakeProviderServer(mutate_during_call)
        try:
            write_config(root, srv2.base_url())
            res = run_cli(
                binary,
                root,
                [
                    "memory", "update-recent",
                    "--db", str(mem_db),
                    "--session-db", str(sess_db),
                    "--agent", "jarvis",
                    "-f", str(target_file),
                ],
            )
            assert res.returncode != 0, f"expected verify failure, got 0: {res.stdout}\n{res.stderr}"
            assert "changed while it was being updated" in res.stderr, res.stderr
            assert "Hand edited mid-run" in target_file.read_text(encoding="utf-8")
            assert "Should be vetoed" not in target_file.read_text(encoding="utf-8")
            # Checkpoint for s2 must NOT have been recorded.
            conn = sqlite3.connect(str(mem_db))
            row = conn.execute("SELECT value FROM memory_meta WHERE key = 'update_recent_offset_s2'").fetchone()
            conn.close()
            assert row is None, f"s2 offset should not advance after verify veto: {row}"
        finally:
            srv2.close()


def test_fencing_conflicts_and_active_deferral(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / "sessions.db"
        mem_db = root / "memory.db"
        recent_path = root / "recent.md"

        t_old = utc_iso(delta_hours=-4)
        t_mid = utc_iso(delta_hours=-2)
        t_recent_active = utc_iso(delta_hours=0)  # active within last 10m -> deferred!
        make_sessions_db(
            sess_db,
            [
                {"id": "s1", "number": 1, "agent": "jarvis", "status": "complete", "updated_at": t_mid},
                {"id": "s_act", "number": 2, "agent": "jarvis", "status": "active", "updated_at": t_recent_active},
            ],
            [
                {"session_id": "s1", "sequence": 0, "role": "user", "text": "Item A is true", "created_at": t_old},
                {"session_id": "s1", "sequence": 1, "role": "user", "text": "Item B is true", "created_at": t_mid},
                {"session_id": "s_act", "sequence": 0, "role": "user", "text": "Still streaming right now", "created_at": t_recent_active},
            ],
        )

        # First run: add Item A and Item B; verify s_act is NOT in prompt!
        def handler1(idx, body):
            return sse_tool_call(
                "c1",
                "edit_recent_memory",
                {
                    "edits": [
                        {"op": "add", "section": "Active work", "text": "Item A", "source": 1},
                        {"op": "add", "section": "Active work", "text": "Item B", "source": 2},
                    ]
                },
            )

        srv1 = FakeProviderServer(handler1)
        try:
            write_config(root, srv1.base_url())
            res = run_cli(
                binary, root,
                ["memory", "update-recent", "--db", str(mem_db), "--session-db", str(sess_db), "--agent", "jarvis", "-f", str(recent_path)],
            )
            assert res.returncode == 0, res.stderr
            prompt = srv1.requests[0]["messages"][-1]["content"]
            assert "Still streaming right now" not in prompt, "recent active session should be deferred"
            content = recent_path.read_text(encoding="utf-8")
            assert "- Item A [" in content and "- Item B [" in content, content
        finally:
            srv1.close()

        # Hand-delete Item A from recent.md, then add a new session whose message is older than file mtime.
        kept_lines = [ln for ln in recent_path.read_text(encoding="utf-8").splitlines() if "Item A" not in ln]
        recent_path.write_text("\n".join(kept_lines) + "\n", encoding="utf-8")

        t_s3 = utc_iso(delta_hours=-1)
        conn = sqlite3.connect(str(sess_db))
        conn.execute(
            "INSERT INTO sessions(id, number, agent, status, updated_at) VALUES ('s3', 3, 'jarvis', 'complete', ?)",
            (utc_iso(delta_hours=0),),
        )
        conn.execute(
            "INSERT INTO messages(session_id, sequence, role, text_content, created_at) VALUES ('s3', 0, 'user', 'Old mention of Item A and conflicting edits on Item B', ?)",
            (t_s3,),
        )
        conn.commit()
        conn.close()

        def handler2(idx, body):
            return sse_tool_call(
                "c2",
                "edit_recent_memory",
                {
                    "edits": [
                        # Older than hand deletion -> fenced (retired-text)!
                        {"op": "add", "section": "Active work", "text": "Item A", "source": 1},
                        # Two conflicting edits targeting item 1 (Item B) -> both rejected!
                        {"op": "confirm", "id": 1, "source": 1},
                        {"op": "remove", "id": 1, "reason": "resolved", "source": 1},
                    ]
                },
            )

        srv2 = FakeProviderServer(handler2)
        try:
            write_config(root, srv2.base_url())
            res = run_cli(
                binary, root,
                ["memory", "update-recent", "--db", str(mem_db), "--session-db", str(sess_db), "--agent", "jarvis", "-f", str(recent_path)],
            )
            assert res.returncode == 0, res.stderr
            assert "retired-text=1" in res.stderr, res.stderr
            assert "conflicting=2" in res.stderr, res.stderr
            final = recent_path.read_text(encoding="utf-8")
            assert "Item A" not in final, "hand-deleted Item A should stay fenced"
            assert "Item B" in final, "conflicting edits should leave Item B untouched"
        finally:
            srv2.close()

        # Tiny --target-recent-tokens below minimum budget must be rejected before provider call.
        res = run_cli(
            binary, root,
            ["memory", "update-recent", "--db", str(mem_db), "--session-db", str(sess_db), "--target-recent-tokens", "5", "-f", str(recent_path)],
        )
        assert res.returncode != 0, "expected error for tiny --target-recent-tokens"
        assert "too small" in res.stderr, res.stderr


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else str(Path("./term-llm").resolve())
    test_basic_dry_run_and_idle_idempotency(binary)
    test_lock_permissions_symlink_backup_and_verify(binary)
    test_fencing_conflicts_and_active_deferral(binary)
    print("ok: test_memory_update_recent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
