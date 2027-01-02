#!/usr/bin/env python3
"""POST /v1/worktrees/switch and /v1/projects/{id}/worktrees/switch: switches and refusals change nothing."""

import http.client
import json
from pathlib import Path
import socket
import sqlite3
import subprocess as sp
import sys
import tempfile
import time

from web_fixture import Web, setup


def run_git(cwd: Path, env: dict, *args: str) -> str:
    res = sp.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"
    return res.stdout


def start_server(exe: Path, cwd: Path, env: dict, extra_args: list[str]):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = sp.Popen(
        [str(exe), "serve", "web", *extra_args, "--port", str(port)],
        cwd=cwd,
        env=env,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
    )
    for _ in range(150):
        if proc.poll() is not None:
            raise AssertionError(proc.stdout.read()[:500])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc, port
        except OSError:
            time.sleep(0.02)
    proc.kill()
    raise AssertionError("server did not start")


def request(port: int, method: str, path: str, body: bytes = b"", headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def session_binding(db_path: Path, sid: str) -> tuple[str, str]:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT COALESCE(cwd,''), COALESCE(worktree_dir,'') FROM sessions WHERE id = ?", (sid,)).fetchone()
        assert row is not None, sid
        return row[0], row[1]
    finally:
        conn.close()


def main():
    binary = sys.argv[1]
    token = "wt-switch-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: auth 401, GET -> 405 Allow: POST, POST -> 409.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.request("POST", "/ui/v1/worktrees/switch", b'{"dir":""}', {"Content-Type": "application/json"})
        assert st == 401, st
        st, hdrs, _ = w.get("/ui/v1/worktrees/switch", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST", (st, hdrs)
        st, _, body = w.request("POST", "/ui/v1/worktrees/switch", b'{"dir":""}', jauth)
        assert st == 409 and b"not a git repository" in body, (st, body)

    # 2. Disposable repo: legacy switch + refusals + project-scoped switch + cross-project refusal.
    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        data_dir = home / ".local/share/term-llm"
        env["XDG_DATA_HOME"] = str(home / ".local/share")
        env["GIT_AUTHOR_NAME"] = "Test"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        repo = tmp / "repo-sw"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "README.md").write_text("sw\n")
        run_git(repo, env, "add", "README.md")
        run_git(repo, env, "commit", "-m", "init")

        unmanaged = tmp / "ext-wt"
        run_git(repo, env, "worktree", "add", "--detach", str(unmanaged), "HEAD")

        other_dir = tmp / "other-ws"
        other_dir.mkdir()

        proc, port = start_server(exe, repo, env, ["--no-projects", "--token", token])
        try:
            st, _, b = request(port, "POST", "/ui/v1/worktrees", b'{"name":"sw-wt","clean":true}', jauth)
            assert st == 200, (st, b)
            wt_dir = Path(json.loads(b)["worktree"]["dir"]).resolve()

            escape = wt_dir.parent / "escape-link"
            escape.symlink_to(unmanaged)

            db_path = data_dir / "sessions.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, project_id, status, archived, created_at, updated_at)
                       VALUES('sess-root', 301, 'Root Chat', 'root', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, '', '', 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(repo.resolve()),),
                )
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, project_id, status, archived, created_at, updated_at)
                       VALUES('sess-other', 302, 'Other Chat', 'other', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, '', '', 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(other_dir.resolve()),),
                )
                conn.commit()
            finally:
                conn.close()

            sauth = {**jauth, "X-Term-LLM-Session-ID": "sess-root"}

            # Missing session id -> 400.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", b'{"dir":""}', jauth)
            assert st == 400, (st, body)

            # Unknown session -> 404.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", b'{"dir":""}', {**jauth, "X-Term-LLM-Session-ID": "nope"})
            assert st == 404, (st, body)

            # Unmanaged worktree refused -> 400; DB unchanged.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", json.dumps({"dir": str(unmanaged)}).encode(), sauth)
            assert st == 400, (st, body)
            assert session_binding(db_path, "sess-root") == (str(repo.resolve()), "")

            # Symlink escape refused -> 400; DB unchanged.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", json.dumps({"dir": str(escape)}).encode(), sauth)
            assert st == 400, (st, body)
            assert session_binding(db_path, "sess-root") == (str(repo.resolve()), "")

            # Session belonging to another workspace refused -> 409; DB unchanged.
            st, _, body = request(
                port,
                "POST",
                "/ui/v1/worktrees/switch",
                json.dumps({"dir": str(wt_dir)}).encode(),
                {**jauth, "X-Term-LLM-Session-ID": "sess-other"},
            )
            assert st == 409, (st, body)
            assert session_binding(db_path, "sess-other") == (str(other_dir.resolve()), "")

            # Valid switch to managed worktree -> 200; DB updated and in_use visible!
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", json.dumps({"dir": str(wt_dir)}).encode(), sauth)
            assert st == 200, (st, body)
            res = json.loads(body)
            assert Path(res["cwd"]).resolve() == wt_dir and Path(res["worktree_dir"]).resolve() == wt_dir, res
            assert session_binding(db_path, "sess-root") == (str(wt_dir), str(wt_dir))

            # Idempotent re-switch to same worktree -> 200.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", json.dumps({"dir": str(wt_dir)}).encode(), sauth)
            assert st == 200, (st, body)

            # Switch back to root (dir == "") -> 200; worktree_dir cleared.
            st, _, body = request(port, "POST", "/ui/v1/worktrees/switch", json.dumps({"dir": ""}).encode(), sauth)
            assert st == 200, (st, body)
            res = json.loads(body)
            assert Path(res["cwd"]).resolve() == repo.resolve() and res["worktree_dir"] == "", res
            assert session_binding(db_path, "sess-root") == (str(repo.resolve()), "")
        finally:
            proc.terminate()
            proc.wait(timeout=5)

        # 3. Project-scoped switch + unbound/cross-project refusals.
        proc, port = start_server(exe, repo, env, ["--projects", "--token", token])
        try:
            p1_id = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"][0]["id"]
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, project_id, status, archived, created_at, updated_at)
                       VALUES('sess-p1', 303, 'P1 Chat', 'p1', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, '', ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(repo.resolve()), p1_id),
                )
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, project_id, status, archived, created_at, updated_at)
                       VALUES('sess-unbound', 304, 'Unbound', 'u', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, '', '', 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(repo.resolve()),),
                )
                conn.commit()
            finally:
                conn.close()

            # Unbound session refused on project route -> 409; unchanged.
            st, _, body = request(
                port,
                "POST",
                f"/ui/v1/projects/{p1_id}/worktrees/switch",
                json.dumps({"dir": str(wt_dir)}).encode(),
                {**jauth, "X-Term-LLM-Session-ID": "sess-unbound"},
            )
            assert st == 409, (st, body)
            assert session_binding(db_path, "sess-unbound") == (str(repo.resolve()), "")

            # Project-bound session refused on legacy route when projects enabled -> 409; unchanged.
            st, _, body = request(
                port,
                "POST",
                "/ui/v1/worktrees/switch",
                json.dumps({"dir": str(wt_dir)}).encode(),
                {**jauth, "X-Term-LLM-Session-ID": "sess-p1"},
            )
            assert st == 409, (st, body)
            assert session_binding(db_path, "sess-p1") == (str(repo.resolve()), "")

            # Project-bound session succeeds on its project route -> 200.
            st, _, body = request(
                port,
                "POST",
                f"/ui/v1/projects/{p1_id}/worktrees/switch",
                json.dumps({"dir": str(wt_dir)}).encode(),
                {**jauth, "X-Term-LLM-Session-ID": "sess-p1"},
            )
            assert st == 200, (st, body)
            assert session_binding(db_path, "sess-p1") == (str(wt_dir), str(wt_dir))
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
