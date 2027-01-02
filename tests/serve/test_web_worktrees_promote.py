#!/usr/bin/env python3
"""POST /v1/worktrees/promote and /v1/projects/{id}/worktrees/promote: promote, dirty root, in-use keep, and half-way rollback."""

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
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def post_json(port: int, path: str, payload: dict, headers: dict):
    return request(port, "POST", path, json.dumps(payload).encode(), headers)


def main():
    binary = sys.argv[1]
    token = "wt-promote-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: auth 401, GET -> 405 Allow: POST, POST -> 409 with deprecation headers.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.request("POST", "/ui/v1/worktrees/promote", b'{"dir":"/tmp","branch":"b"}', {"Content-Type": "application/json"})
        assert st == 401, st
        st, hdrs, _ = w.get("/ui/v1/worktrees/promote", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST" and hdrs.get("deprecation") == "true", (st, hdrs)
        st, hdrs, body = w.request("POST", "/ui/v1/worktrees/promote", b'{"dir":"/tmp","branch":"b"}', jauth)
        assert st == 409 and hdrs.get("deprecation") == "true" and b"not a git repository" in body, (st, hdrs, body)

    # 2. Disposable repo: validation, dirty root, half-way rollback, in-use keep, clean promote + cleanup.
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

        repo = tmp / "repo-promote"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "base.txt").write_text("base\n")
        run_git(repo, env, "add", "base.txt")
        run_git(repo, env, "commit", "-m", "init")

        unmanaged = tmp / "ext-promote"
        run_git(repo, env, "worktree", "add", "--detach", str(unmanaged), "HEAD")

        proc, port = start_server(exe, repo, env, ["--no-projects", "--token", token])
        try:
            # Missing dir or branch -> 400.
            st, _, _ = post_json(port, "/ui/v1/worktrees/promote", {"dir": ""}, jauth)
            assert st == 400, st
            st, _, _ = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(unmanaged), "branch": ""}, jauth)
            assert st == 400, st
            # Unmanaged worktree -> 400.
            st, _, _ = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(unmanaged), "branch": "feat"}, jauth)
            assert st == 400, st

            # Create a managed worktree with one committed change and one dirty uncommitted change.
            st, _, b = post_json(port, "/ui/v1/worktrees", {"name": "wt-prom", "clean": True}, jauth)
            assert st == 200, (st, b)
            wt = Path(json.loads(b)["worktree"]["dir"])
            (wt / "committed.txt").write_text("committed change\n")
            run_git(wt, env, "add", "committed.txt")
            run_git(wt, env, "commit", "-m", "worktree commit")
            (wt / "dirty.txt").write_text("dirty change\n")

            # Existing branch ("main") and invalid branch ("bad..name") refused -> 500; root stays on main, wt intact.
            st, _, body = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(wt), "branch": "main"}, jauth)
            assert st == 500, (st, body)
            st, _, body = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(wt), "branch": "bad..name"}, jauth)
            assert st == 500, (st, body)
            assert run_git(repo, env, "branch", "--show-current").strip() == "main"
            assert wt.exists() and (wt / "dirty.txt").read_text() == "dirty change\n"

            # Dirty root refused -> 409 root_dirty; branch NOT created, root & worktree untouched.
            (repo / "dirty-root.txt").write_text("keep root dirty\n")
            st, _, body = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(wt), "branch": "feat-dirty"}, jauth)
            assert st == 409, (st, body)
            res = json.loads(body)
            assert res["error"] == "root_dirty", res
            assert "feat-dirty" not in run_git(repo, env, "branch", "--list")
            assert run_git(repo, env, "branch", "--show-current").strip() == "main"
            assert (repo / "dirty-root.txt").read_text() == "keep root dirty\n"
            assert wt.exists() and (wt / "dirty.txt").read_text() == "dirty change\n"
            (repo / "dirty-root.txt").unlink()

            # Half-way failure: .git/index.lock causes checkout to fail AFTER branch creation ->
            # rollback MUST delete the new branch, keep root on main, and preserve all worktree files!
            lock_path = repo / ".git/index.lock"
            lock_path.write_text("locked\n")
            try:
                st, _, body = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(wt), "branch": "feat-rollback"}, jauth)
                assert st == 500, (st, body)
                assert "feat-rollback" not in run_git(repo, env, "branch", "--list")
                assert run_git(repo, env, "branch", "--show-current").strip() == "main"
                assert wt.exists() and (wt / "committed.txt").read_text() == "committed change\n"
                assert (wt / "dirty.txt").read_text() == "dirty change\n"
            finally:
                lock_path.unlink(missing_ok=True)

            # Worktree in use by another session -> promote succeeds, moves caller to root, KEEPS worktree!
            db_path = data_dir / "sessions.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES('sess-p-caller', 501, 'PCaller', 'pc', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(wt.resolve()), str(wt.resolve())),
                )
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES('sess-p-other', 502, 'POther', 'po', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(wt.resolve()), str(wt.resolve())),
                )
                conn.commit()
            finally:
                conn.close()

            st, _, body = post_json(
                port,
                "/ui/v1/worktrees/promote",
                {"dir": str(wt), "branch": "feat-inuse"},
                {**jauth, "X-Term-LLM-Session-ID": "sess-p-caller"},
            )
            assert st == 200, (st, body)
            pres = json.loads(body)
            assert pres["result"]["branch"] == "feat-inuse" and pres["result"]["applied"] is True, pres
            assert pres["result"]["original_worktree_still_exists"] is True, pres
            assert pres["session"]["id"] == "sess-p-caller" and not pres["session"].get("worktree_dir"), pres
            assert pres["cleanup"]["removed"] is False and pres["cleanup"]["in_use"][0]["id"] == "sess-p-other", pres
            assert run_git(repo, env, "branch", "--show-current").strip() == "feat-inuse"
            assert (repo / "committed.txt").read_text() == "committed change\n"
            assert (repo / "dirty.txt").read_text() == "dirty change\n"
            assert wt.exists()

            # Clean root back to main and promote a fresh unused worktree -> cleanup removes worktree!
            run_git(repo, env, "reset", "--hard", "HEAD")
            run_git(repo, env, "clean", "-fd")
            run_git(repo, env, "checkout", "main")

            st, _, b2 = post_json(port, "/ui/v1/worktrees", {"name": "wt-prom2", "clean": True}, jauth)
            assert st == 200, (st, b2)
            wt2 = Path(json.loads(b2)["worktree"]["dir"])
            (wt2 / "clean-prom.txt").write_text("promoted cleanly\n")
            st, _, body = post_json(port, "/ui/v1/worktrees/promote", {"dir": str(wt2), "branch": "feat-clean"}, jauth)
            assert st == 200, (st, body)
            pres2 = json.loads(body)
            assert pres2["result"]["branch"] == "feat-clean" and pres2["result"]["applied"] is True, pres2
            assert pres2["result"]["original_worktree_still_exists"] is False, pres2
            assert pres2["cleanup"]["removed"] is True and not wt2.exists(), pres2
            assert run_git(repo, env, "branch", "--show-current").strip() == "feat-clean"
            assert (repo / "clean-prom.txt").read_text() == "promoted cleanly\n"
        finally:
            proc.terminate()
            proc.wait(timeout=5)

        # 3. Project-scoped promote (no Deprecation header) and cross-project refusal.
        repo2 = tmp / "repo-other-promote"
        repo2.mkdir()
        run_git(repo2, env, "init", "-b", "main")
        (repo2 / "other.txt").write_text("other\n")
        run_git(repo2, env, "add", "other.txt")
        run_git(repo2, env, "commit", "-m", "init other")

        proc, port = start_server(exe, repo, env, ["--projects", "--token", token])
        try:
            p1_id = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"][0]["id"]
            st, _, b = post_json(port, "/ui/v1/projects", {"path": str(repo2), "name": "OtherProm"}, jauth)
            assert st == 201, (st, b)
            p2_id = json.loads(b)["project"]["id"]

            st, _, b = post_json(port, f"/ui/v1/projects/{p2_id}/worktrees", {"name": "p2-p", "clean": True}, jauth)
            assert st == 200, (st, b)
            p2_wt = Path(json.loads(b)["worktree"]["dir"])
            (p2_wt / "p2-prom.txt").write_text("p2 promoted\n")

            # Cross-project promote refused -> 400.
            st, _, body = post_json(
                port, f"/ui/v1/projects/{p1_id}/worktrees/promote", {"dir": str(p2_wt), "branch": "cross-b"}, jauth
            )
            assert st == 400, (st, body)
            assert p2_wt.exists() and "cross-b" not in run_git(repo2, env, "branch", "--list")

            # Same-project promote succeeds without Deprecation header.
            st, hdrs, body = post_json(
                port, f"/ui/v1/projects/{p2_id}/worktrees/promote", {"dir": str(p2_wt), "branch": "p2-feat"}, jauth
            )
            assert st == 200 and "deprecation" not in hdrs, (st, hdrs, body)
            assert run_git(repo2, env, "branch", "--show-current").strip() == "p2-feat"
            assert (repo2 / "p2-prom.txt").read_text() == "p2 promoted\n" and not p2_wt.exists()
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
