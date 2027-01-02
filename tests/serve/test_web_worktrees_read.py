#!/usr/bin/env python3
"""Read-only /v1/worktrees and /v1/worktrees/diff: auth, non-git 409, listing, divergence, in_use, diff, and boundary checks."""

import hashlib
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
    assert res.returncode == 0, f"git {args} in {cwd} failed: {res.stderr}"
    return res.stdout


def repo_bucket(data_dir: Path, repo: Path) -> Path:
    canon = str(repo.resolve())
    h = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:8]
    return data_dir.resolve() / "worktrees" / f"{repo.resolve().name.lower()}-{h}"


def start_server(exe: Path, cwd: Path, env: dict, token: str):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = sp.Popen(
        [str(exe), "serve", "web", "--no-projects", "--token", token, "--port", str(port)],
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
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def assert_legacy_headers(hdrs: dict):
    assert hdrs.get("deprecation") == "true", hdrs
    assert hdrs.get("link") == '</v1/projects/{project_id}/worktrees>; rel="successor-version"', hdrs


def main():
    binary = sys.argv[1]
    token = "wt-read-secret"
    auth = {"Authorization": f"Bearer {token}"}

    # 1. Non-git workspace: auth required, GET returns 409 with deprecation headers.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.get("/ui/v1/worktrees")
        assert st == 401, st
        st, _, _ = w.get("/ui/v1/worktrees/diff?dir=/tmp")
        assert st == 401, st

        st, hdrs, body = w.get("/ui/v1/worktrees", headers=auth)
        assert st == 409, (st, body)
        assert_legacy_headers(hdrs)
        assert b"not a git repository" in body, body

        st, hdrs, body = w.get("/ui/v1/worktrees/diff?dir=/tmp", headers=auth)
        assert st == 409, (st, body)
        assert_legacy_headers(hdrs)
        assert b"not a git repository" in body, body

    # 2. Disposable git repository with bare remote, managed worktrees, external worktree,
    #    symlink escape attempt, divergence, dirty files, and active/archived bound sessions.
    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        data_dir = home / ".local/share/term-llm"
        data_dir.mkdir(parents=True)
        env["XDG_DATA_HOME"] = str(home / ".local/share")
        env["GIT_AUTHOR_NAME"] = "Test"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        remote = tmp / "origin.git"
        remote.mkdir()
        run_git(remote, env, "init", "--bare", "-b", "main")

        repo = tmp / "sample-repo"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "README.md").write_text("line1\n")
        run_git(repo, env, "add", "README.md")
        run_git(repo, env, "commit", "-m", "initial")
        base_sha = run_git(repo, env, "rev-parse", "HEAD").strip()

        run_git(repo, env, "remote", "add", "origin", str(remote))
        run_git(repo, env, "push", "-u", "origin", "main")

        bucket = repo_bucket(data_dir, repo)
        bucket.mkdir(parents=True)
        wt_alpha = bucket / "wt-alpha"
        wt_beta = bucket / "wt-beta"
        unmanaged_wt = tmp / "external-wt"

        # wt-beta branches from initial commit (will be 1 behind main).
        run_git(repo, env, "worktree", "add", "-b", "feat-beta", str(wt_beta), base_sha)

        # Advance main by 1 commit (ahead of origin/main by 1).
        (repo / "main.txt").write_text("from main\n")
        run_git(repo, env, "add", "main.txt")
        run_git(repo, env, "commit", "-m", "main ahead")
        main_sha = run_git(repo, env, "rev-parse", "HEAD").strip()

        # wt-alpha is detached from main_sha, commits 1 change (1 ahead of main),
        # plus modifies a tracked file and adds an untracked file.
        run_git(repo, env, "worktree", "add", "--detach", str(wt_alpha), main_sha)
        (wt_alpha / "alpha.txt").write_text("committed in alpha\n")
        run_git(wt_alpha, env, "add", "alpha.txt")
        run_git(wt_alpha, env, "commit", "-m", "alpha commit")
        (wt_alpha / "README.md").write_text("line1\nmodified in alpha\n")
        (wt_alpha / "untracked.txt").write_text("fresh untracked\n")

        # Unmanaged external worktree and symlink escape inside bucket.
        run_git(repo, env, "worktree", "add", "--detach", str(unmanaged_wt), main_sha)
        escape_link = bucket / "escape-link"
        escape_link.symlink_to(unmanaged_wt)

        # Dirty file in root checkout.
        (repo / "root-dirty.txt").write_text("untracked in root\n")

        # Persist metadata for both managed worktrees; wt-beta has newer last_bound_at
        # so it must sort before wt-alpha.
        meta_dir = bucket / ".meta"
        meta_dir.mkdir(parents=True)
        (meta_dir / "wt-alpha.json").write_text(json.dumps({
            "name": "wt-alpha",
            "dir": str(wt_alpha.resolve()),
            "base": main_sha,
            "repo_root": str(repo.resolve()),
            "created_at": "2027-01-02T10:00:00Z",
            "last_bound_at": "2027-01-02T11:00:00Z",
        }))
        (meta_dir / "wt-beta.json").write_text(json.dumps({
            "name": "wt-beta",
            "dir": str(wt_beta.resolve()),
            "base": base_sha,
            "branch": "feat-beta",
            "repo_root": str(repo.resolve()),
            "created_at": "2027-01-02T09:00:00Z",
            "last_bound_at": "2027-01-02T12:00:00Z",
        }))

        # Start server once so it initializes sessions.db, then seed one active and one
        # archived session bound to wt-alpha.
        proc, port = start_server(exe, repo, env, token)
        try:
            st, hdrs, body = request(port, "GET", "/ui/v1/worktrees", headers=auth)
            assert st == 200, (st, body)
            assert_legacy_headers(hdrs)
            data = json.loads(body)
            rows = data["worktrees"]
            assert len(rows) == 3, rows

            root_row = rows[0]
            assert root_row["name"] == "root", root_row
            assert root_row["root"] is True, root_row
            assert Path(root_row["dir"]).resolve() == repo.resolve(), root_row
            assert root_row["branch"] == "main", root_row
            assert root_row["detached"] is False, root_row
            assert root_row["head_sha"] == main_sha, root_row
            assert root_row["upstream"] == "origin/main", root_row
            assert root_row["upstream_available"] is True, root_row
            assert root_row["ahead"] == 1 and root_row["behind"] == 0 and root_row["diverged"] is False, root_row
            assert root_row["dirty_files"] == 1, root_row
            assert root_row["status"] == "ready", root_row
            assert root_row["created_at"] == "0001-01-01T00:00:00Z", root_row

            # Managed worktree ordering: wt-beta (last_bound 12:00) before wt-alpha (11:00).
            beta_row, alpha_row = rows[1], rows[2]
            assert beta_row["name"] == "wt-beta", beta_row
            assert beta_row.get("root") is None, beta_row
            assert beta_row["branch"] == "feat-beta" and beta_row["detached"] is False, beta_row
            assert beta_row["main_branch"] == "main", beta_row
            assert beta_row["main_divergence_available"] is True, beta_row
            assert beta_row["main_ahead"] == 0 and beta_row["main_behind"] == 1, beta_row
            assert beta_row["dirty_files"] == 0, beta_row

            assert alpha_row["name"] == "wt-alpha", alpha_row
            assert alpha_row["detached"] is True and not alpha_row.get("branch"), alpha_row
            assert alpha_row["base"] == main_sha, alpha_row
            assert alpha_row["main_branch"] == "main", alpha_row
            assert alpha_row["main_divergence_available"] is True, alpha_row
            assert alpha_row["main_ahead"] == 1 and alpha_row["main_behind"] == 0, alpha_row
            assert alpha_row["dirty_files"] == 2, alpha_row

            # Unmanaged worktree must not appear.
            listed_dirs = {Path(r["dir"]).resolve() for r in rows}
            assert unmanaged_wt.resolve() not in listed_dirs, listed_dirs

            # Seed active + archived sessions bound to wt-alpha in sessions.db and verify in_use.
            db_path = data_dir / "sessions.db"
            assert db_path.exists(), db_path
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES(?, ?, ?, ?, 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:30:00Z')""",
                    ("sess-active-wt", 101, "Alpha Session", "summary fallback", str(wt_alpha.resolve()), str(wt_alpha.resolve())),
                )
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES(?, ?, ?, ?, 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 1, '2027-01-02T12:00:00Z', '2027-01-02T12:31:00Z')""",
                    ("sess-archived-wt", 102, "Archived Session", "archived", str(wt_alpha.resolve()), str(wt_alpha.resolve())),
                )
                conn.commit()
            finally:
                conn.close()

            st, hdrs, body = request(port, "GET", "/ui/v1/worktrees", headers=auth)
            assert st == 200, (st, body)
            rows = json.loads(body)["worktrees"]
            alpha_row = next(r for r in rows if r["name"] == "wt-alpha")
            beta_row = next(r for r in rows if r["name"] == "wt-beta")
            assert "in_use" not in beta_row, beta_row
            in_use = alpha_row.get("in_use")
            assert isinstance(in_use, list) and len(in_use) == 1, alpha_row
            assert in_use[0]["id"] == "sess-active-wt", in_use
            assert in_use[0]["number"] == 101, in_use
            assert in_use[0]["name"] == "Alpha Session", in_use
            assert in_use[0]["title"] == "Alpha Session", in_use
            assert in_use[0]["status"] == "active", in_use
            assert in_use[0]["updated_at"].startswith("2027-01-02T12:30:00"), in_use

            # GET /v1/worktrees/diff for managed wt-alpha includes committed, tracked, and untracked changes.
            st, hdrs, body = request(
                port,
                "GET",
                f"/ui/v1/worktrees/diff?dir={quote(str(wt_alpha.resolve()), safe='')}",
                headers=auth,
            )
            assert st == 200, (st, body)
            assert_legacy_headers(hdrs)
            diff_doc = json.loads(body)
            assert diff_doc["truncated"] is False, diff_doc
            assert "truncation_reasons" not in diff_doc, diff_doc
            assert "committed in alpha" in diff_doc["diff"], diff_doc
            assert "modified in alpha" in diff_doc["diff"], diff_doc
            assert "fresh untracked" in diff_doc["diff"], diff_doc

            # Boundary rejections on /v1/worktrees/diff: missing dir, root, unmanaged, symlink escape, missing path.
            for bad_query in (
                "",
                f"?dir={quote(str(repo.resolve()), safe='')}",
                f"?dir={quote(str(unmanaged_wt.resolve()), safe='')}",
                f"?dir={quote(str(escape_link), safe='')}",
                f"?dir={quote(str(bucket / 'does-not-exist'), safe='')}",
                "?dir=.",
            ):
                st, hdrs, body = request(port, "GET", f"/ui/v1/worktrees/diff{bad_query}", headers=auth)
                assert st == 400, (bad_query, st, body)
                assert_legacy_headers(hdrs)

            # Method rejections.
            st, hdrs, body = request(port, "POST", "/ui/v1/worktrees/diff", b"{}", {**auth, "Content-Type": "application/json"})
            assert st == 405, (st, body)
            assert hdrs.get("allow") == "GET", hdrs
            assert_legacy_headers(hdrs)

            st, hdrs, body = request(port, "PUT", "/ui/v1/worktrees", b"{}", {**auth, "Content-Type": "application/json"})
            assert st == 405, (st, body)
            assert "GET" in hdrs.get("allow", ""), hdrs
            assert_legacy_headers(hdrs)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    main()
