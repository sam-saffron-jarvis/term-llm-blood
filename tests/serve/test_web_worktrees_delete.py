#!/usr/bin/env python3
"""DELETE /v1/worktrees and /v1/projects/{id}/worktrees: dirty, in-use, boundary, cross-project refusals change nothing."""

import http.client
import json
from pathlib import Path
import socket
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
from urllib.parse import quote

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


def main():
    binary = sys.argv[1]
    token = "wt-del-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: 401 unauth, 409 auth.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.request("DELETE", "/ui/v1/worktrees?dir=/tmp")
        assert st == 401, st
        st, hdrs, body = w.request("DELETE", "/ui/v1/worktrees?dir=/tmp", headers=auth)
        assert st == 409 and hdrs.get("deprecation") == "true", (st, hdrs, body)
        assert b"not a git repository" in body, body

    # 2. Disposable repo: refusals change nothing; clean & force deletes succeed.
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

        repo = tmp / "repo-del"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "file.txt").write_text("hello\n")
        run_git(repo, env, "add", "file.txt")
        run_git(repo, env, "commit", "-m", "init")

        unmanaged = tmp / "external-wt"
        run_git(repo, env, "worktree", "add", "--detach", str(unmanaged), "HEAD")
        (unmanaged / "keep.txt").write_text("external\n")

        proc, port = start_server(exe, repo, env, ["--no-projects", "--token", token])
        try:
            # Create two managed worktrees: one clean, one dirty + in-use.
            st, _, b1 = request(port, "POST", "/ui/v1/worktrees", b'{"name":"clean-del","clean":true}', jauth)
            assert st == 200, (st, b1)
            wt_clean = Path(json.loads(b1)["worktree"]["dir"])

            st, _, b2 = request(port, "POST", "/ui/v1/worktrees", b'{"name":"busy-del","clean":true}', jauth)
            assert st == 200, (st, b2)
            wt_busy = Path(json.loads(b2)["worktree"]["dir"])
            (wt_busy / "unsaved.txt").write_text("important\n")

            # Symlink inside managed bucket pointing outside.
            escape = wt_clean.parent / "escape-link"
            escape.symlink_to(unmanaged)

            # Unauthenticated DELETE denied; worktree still exists.
            st, _, _ = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_clean), safe='')}")
            assert st == 401, st
            assert wt_clean.exists()

            # Boundary refusals: missing dir, root, unmanaged external worktree, symlink escape.
            for bad in ("", str(repo.resolve()), str(unmanaged.resolve()), str(escape)):
                q = f"?dir={quote(bad, safe='')}" if bad else ""
                st, hdrs, body = request(port, "DELETE", f"/ui/v1/worktrees{q}&force=1" if q else "/ui/v1/worktrees", headers=auth)
                assert st == 400 and hdrs.get("deprecation") == "true", (bad, st, hdrs, body)
            assert (repo / "file.txt").read_text() == "hello\n"
            assert (unmanaged / "keep.txt").read_text() == "external\n"

            # Dirty worktree refused without force; file untouched.
            st, hdrs, body = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_busy), safe='')}", headers=auth)
            assert st == 409 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            assert b"uncommitted changes" in body, body
            assert (wt_busy / "unsaved.txt").read_text() == "important\n"

            # In-use worktree refused without force (even if clean!).
            db_path = data_dir / "sessions.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES('sess-in-use', 201, 'Bound Chat', 'bound', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(wt_clean.resolve()), str(wt_clean.resolve())),
                )
                conn.commit()
            finally:
                conn.close()

            st, hdrs, body = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_clean), safe='')}", headers=auth)
            assert st == 409 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            conflict = json.loads(body)
            assert conflict["error"] == "worktree in use", conflict
            assert conflict["in_use"][0]["id"] == "sess-in-use", conflict
            assert wt_clean.exists() and (wt_clean / "file.txt").read_text() == "hello\n"

            # Archive the session -> now wt_clean is no longer in use, clean delete succeeds.
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("UPDATE sessions SET archived = 1 WHERE id = 'sess-in-use'")
                conn.commit()
            finally:
                conn.close()

            st, hdrs, body = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_clean), safe='')}", headers=auth)
            assert st == 200 and json.loads(body) == {"ok": True}, (st, body)
            assert not wt_clean.exists()

            # Force delete removes dirty worktree.
            st, hdrs, body = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_busy), safe='')}&force=1", headers=auth)
            assert st == 200 and json.loads(body) == {"ok": True}, (st, body)
            assert not wt_busy.exists()

            # Fail-closed check: if the in-use DB lookup fails, DELETE must return 500 and keep the worktree!
            st, _, b3 = request(port, "POST", "/ui/v1/worktrees", b'{"name":"fail-closed","clean":true}', jauth)
            assert st == 200, (st, b3)
            wt_fc = Path(json.loads(b3)["worktree"]["dir"])
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("ALTER TABLE sessions RENAME COLUMN worktree_dir TO worktree_dir_broken")
                conn.commit()
            finally:
                conn.close()
            try:
                st, _, body = request(port, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_fc), safe='')}", headers=auth)
                assert st == 500, (st, body)
                assert wt_fc.exists() and (wt_fc / "file.txt").read_text() == "hello\n"
            finally:
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute("ALTER TABLE sessions RENAME COLUMN worktree_dir_broken TO worktree_dir")
                    conn.commit()
                finally:
                    conn.close()
        finally:
            proc.terminate()
            proc.wait(timeout=5)

        # 3. Project-scoped DELETE and cross-project refusal.
        repo2 = tmp / "repo-other"
        repo2.mkdir()
        run_git(repo2, env, "init", "-b", "main")
        (repo2 / "other.txt").write_text("other\n")
        run_git(repo2, env, "add", "other.txt")
        run_git(repo2, env, "commit", "-m", "init other")

        proc, port = start_server(exe, repo, env, ["--projects", "--token", token])
        try:
            p1_id = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"][0]["id"]
            st, _, b = request(port, "POST", "/ui/v1/projects", json.dumps({"path": str(repo2), "name": "Other"}).encode(), jauth)
            assert st == 201, (st, b)
            p2_id = json.loads(b)["project"]["id"]

            st, _, b = request(port, "POST", f"/ui/v1/projects/{p2_id}/worktrees", b'{"name":"p2-wt","clean":true}', jauth)
            assert st == 200, (st, b)
            p2_wt = Path(json.loads(b)["worktree"]["dir"])

            # Cross-project DELETE refused with 400 and leaves p2_wt untouched!
            st, _, body = request(port, "DELETE", f"/ui/v1/projects/{p1_id}/worktrees?dir={quote(str(p2_wt), safe='')}&force=1", headers=auth)
            assert st == 400, (st, body)
            assert p2_wt.exists() and (p2_wt / "other.txt").read_text() == "other\n"

            # Same-project DELETE succeeds without Deprecation header.
            st, hdrs, body = request(port, "DELETE", f"/ui/v1/projects/{p2_id}/worktrees?dir={quote(str(p2_wt), safe='')}", headers=auth)
            assert st == 200 and json.loads(body) == {"ok": True}, (st, body)
            assert "deprecation" not in hdrs, hdrs
            assert not p2_wt.exists()
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
