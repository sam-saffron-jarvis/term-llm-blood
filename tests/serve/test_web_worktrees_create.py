#!/usr/bin/env python3
"""POST /v1/worktrees and /v1/projects/{id}/worktrees: create, clean vs move changes, and refusals leave repo untouched."""

import http.client
import json
from pathlib import Path
import socket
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


def post_json(port: int, path: str, payload, headers: dict):
    return request(port, "POST", path, json.dumps(payload).encode("utf-8"), headers)


def main():
    binary = sys.argv[1]
    token = "wt-create-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: auth required (401) and POST returns 409 with deprecation headers.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.request("POST", "/ui/v1/worktrees", b'{"name":"x"}', {"Content-Type": "application/json"})
        assert st == 401, st
        st, hdrs, body = w.request("POST", "/ui/v1/worktrees", b'{"name":"x"}', jauth)
        assert st == 409, (st, body)
        assert hdrs.get("deprecation") == "true", hdrs
        assert b"not a git repository" in body, body

    # 2. Disposable Git repository: clean create, duplicate refusal, bad-base refusal, move-changes create.
    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        env["XDG_DATA_HOME"] = str(home / ".local/share")
        env["GIT_AUTHOR_NAME"] = "Test"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        repo = tmp / "repo-create"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "app.txt").write_text("base\n")
        run_git(repo, env, "add", "app.txt")
        run_git(repo, env, "commit", "-m", "initial")

        # Create dirty tracked + untracked changes in root checkout.
        (repo / "app.txt").write_text("base\nlocal edit\n")
        (repo / "notes.txt").write_text("untracked note\n")

        proc, port = start_server(exe, repo, env, ["--no-projects", "--token", token])
        try:
            # Unauthenticated POST denied and changes nothing.
            st, _, _ = post_json(port, "/ui/v1/worktrees", {"name": "unauth", "clean": True}, {"Content-Type": "application/json"})
            assert st == 401, st
            assert len(json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]) == 1

            # Invalid JSON refused with 400 and changes nothing.
            st, hdrs, body = request(port, "POST", "/ui/v1/worktrees", b"{bad", jauth)
            assert st == 400 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            assert (repo / "app.txt").read_text() == "base\nlocal edit\n"
            assert (repo / "notes.txt").read_text() == "untracked note\n"

            # Clean create leaves root dirty changes intact and creates clean detached worktree.
            st, hdrs, body = post_json(port, "/ui/v1/worktrees", {"name": "clean-one", "clean": True}, jauth)
            assert st == 200, (st, body)
            assert hdrs.get("deprecation") == "true", hdrs
            wt_clean = json.loads(body)["worktree"]
            assert wt_clean["name"] == "clean-one" and wt_clean["detached"] is True, wt_clean
            assert wt_clean["dirty_files"] == 0, wt_clean
            clean_dir = Path(wt_clean["dir"])
            assert (clean_dir / "app.txt").read_text() == "base\n"
            assert not (clean_dir / "notes.txt").exists()
            # Root still holds its dirty changes untouched.
            assert (repo / "app.txt").read_text() == "base\nlocal edit\n"
            assert (repo / "notes.txt").read_text() == "untracked note\n"

            # Duplicate name refused with 409; existing worktree and root unchanged.
            (clean_dir / "sentinel.txt").write_text("keep me\n")
            st, hdrs, body = post_json(port, "/ui/v1/worktrees", {"name": "clean-one", "clean": True}, jauth)
            assert st == 409, (st, body)
            assert hdrs.get("deprecation") == "true", hdrs
            assert (clean_dir / "sentinel.txt").read_text() == "keep me\n"
            assert (repo / "app.txt").read_text() == "base\nlocal edit\n"

            # Bad base ref refused; root changes untouched and no worktree left behind.
            before_list = json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]
            st, _, body = post_json(
                port, "/ui/v1/worktrees", {"name": "bad-base", "base": "no-such-ref-xyz", "clean": False}, jauth
            )
            assert st == 500, (st, body)
            assert (repo / "app.txt").read_text() == "base\nlocal edit\n"
            assert (repo / "notes.txt").read_text() == "untracked note\n"
            assert run_git(repo, env, "stash", "list").strip() == ""
            after_list = json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]
            assert len(after_list) == len(before_list), after_list

            # Existing branch name refused; root changes untouched and no worktree left behind.
            st, _, body = post_json(
                port, "/ui/v1/worktrees", {"name": "dup-branch", "branch": "main", "clean": False}, jauth
            )
            assert st == 500, (st, body)
            assert (repo / "app.txt").read_text() == "base\nlocal edit\n"
            assert (repo / "notes.txt").read_text() == "untracked note\n"
            assert run_git(repo, env, "stash", "list").strip() == ""
            after_dup_branch = json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]
            assert len(after_dup_branch) == len(before_list), after_dup_branch

            # Move-changes create with explicit branch transfers root edits to new worktree and cleans root.
            st, hdrs, body = post_json(
                port, "/ui/v1/worktrees", {"name": "moved-one", "branch": "feat-moved", "clean": False}, jauth
            )
            assert st == 200, (st, body)
            wt_moved = json.loads(body)["worktree"]
            assert wt_moved["name"] == "moved-one" and wt_moved["branch"] == "feat-moved", wt_moved
            assert wt_moved["detached"] is False and wt_moved["dirty_files"] == 2, wt_moved
            moved_dir = Path(wt_moved["dir"])
            assert (moved_dir / "app.txt").read_text() == "base\nlocal edit\n"
            assert (moved_dir / "notes.txt").read_text() == "untracked note\n"
            assert run_git(repo, env, "status", "--porcelain").strip() == ""
            assert run_git(repo, env, "stash", "list").strip() == ""
        finally:
            proc.terminate()
            proc.wait(timeout=5)

        # 3. Project-scoped POST /v1/projects/{id}/worktrees (no Deprecation header, 409 on non-Git project).
        plain_dir = tmp / "plain-dir"
        plain_dir.mkdir()
        proc, port = start_server(exe, repo, env, ["--projects", "--token", token])
        try:
            boot_id = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"][0]["id"]
            st, hdrs, body = post_json(
                port, f"/ui/v1/projects/{boot_id}/worktrees", {"name": "proj-wt", "clean": True}, jauth
            )
            assert st == 200, (st, body)
            assert "deprecation" not in hdrs, hdrs
            assert json.loads(body)["worktree"]["name"] == "proj-wt", body

            st, _, body = post_json(port, "/ui/v1/projects", {"path": str(plain_dir), "name": "Plain"}, jauth)
            assert st == 201, (st, body)
            plain_id = json.loads(body)["project"]["id"]
            st, _, body = post_json(
                port, f"/ui/v1/projects/{plain_id}/worktrees", {"name": "nope", "clean": True}, jauth
            )
            assert st == 409 and json.loads(body)["error"]["code"] == "worktrees_unavailable", (st, body)
        finally:
            proc.terminate()
            proc.wait(timeout=5)

        # 4. Submodule initialization on create AND rollback on broken submodule fetch.
        sub_env = dict(
            env,
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="protocol.file.allow",
            GIT_CONFIG_VALUE_0="always",
        )
        sub_src = tmp / "sub-src"
        sub_src.mkdir()
        run_git(sub_src, sub_env, "init", "-b", "main")
        (sub_src / "lib.txt").write_text("submodule content\n")
        run_git(sub_src, sub_env, "add", "lib.txt")
        run_git(sub_src, sub_env, "commit", "-m", "sub init")

        super_repo = tmp / "super-repo"
        super_repo.mkdir()
        run_git(super_repo, sub_env, "init", "-b", "main")
        (super_repo / "top.txt").write_text("top base\n")
        run_git(super_repo, sub_env, "submodule", "add", str(sub_src), "submod")
        run_git(super_repo, sub_env, "add", ".")
        run_git(super_repo, sub_env, "commit", "-m", "super init")

        proc, port = start_server(exe, super_repo, sub_env, ["--no-projects", "--token", token])
        try:
            # Healthy submodule is populated in the new worktree.
            st, _, body = post_json(port, "/ui/v1/worktrees", {"name": "sub-ok", "clean": True}, jauth)
            assert st == 200, (st, body)
            wt_sub_ok = Path(json.loads(body)["worktree"]["dir"])
            assert (wt_sub_ok / "submod" / "lib.txt").read_text() == "submodule content\n"

            # Break submodule source so submodule update fails during a move-changes create.
            import shutil
            shutil.rmtree(sub_src)
            (super_repo / "top.txt").write_text("top dirty\n")
            (super_repo / "untracked.txt").write_text("must survive rollback\n")

            before_wts = json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]
            st, _, body = post_json(port, "/ui/v1/worktrees", {"name": "sub-fail", "clean": False}, jauth)
            assert st == 500, (st, body)
            # Failed worktree is gone and root has ALL its dirty changes back!
            assert not (wt_sub_ok.parent / "sub-fail").exists()
            after_wts = json.loads(request(port, "GET", "/ui/v1/worktrees", headers=auth)[2])["worktrees"]
            assert len(after_wts) == len(before_wts), after_wts
            assert (super_repo / "top.txt").read_text() == "top dirty\n"
            assert (super_repo / "untracked.txt").read_text() == "must survive rollback\n"
            assert run_git(super_repo, sub_env, "stash", "list").strip() == ""
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
