#!/usr/bin/env python3
"""POST /v1/worktrees/merge and /v1/projects/{id}/worktrees/merge: dirty root, conflict reset, in-use keep, commit, and refusals."""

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


def post_json(port: int, path: str, payload, headers: dict):
    return request(port, "POST", path, json.dumps(payload).encode("utf-8"), headers)


def main():
    binary = sys.argv[1]
    token = "wt-merge-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: auth 401, GET -> 405 Allow: POST, POST -> 409 with deprecation headers.
    with Web(binary, "--no-projects", "--token", token, auth=True) as w:
        st, _, _ = w.request("POST", "/ui/v1/worktrees/merge", b'{"dir":"/tmp"}', {"Content-Type": "application/json"})
        assert st == 401, st
        st, hdrs, _ = w.get("/ui/v1/worktrees/merge", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST" and hdrs.get("deprecation") == "true", (st, hdrs)
        st, hdrs, body = w.request("POST", "/ui/v1/worktrees/merge", b'{"dir":"/tmp"}', jauth)
        assert st == 409 and hdrs.get("deprecation") == "true" and b"not a git repository" in body, (st, hdrs, body)

    # 2. Disposable Git repo: refusals change nothing; keep, commit, caller-move, and cleanup work.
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

        repo = tmp / "repo-merge"
        repo.mkdir()
        run_git(repo, env, "init", "-b", "main")
        (repo / "shared.txt").write_text("base line\n")
        run_git(repo, env, "add", "shared.txt")
        run_git(repo, env, "commit", "-m", "initial")

        unmanaged = tmp / "ext-merge-wt"
        run_git(repo, env, "worktree", "add", "--detach", str(unmanaged), "HEAD")
        (unmanaged / "ext.txt").write_text("ext change\n")

        proc, port = start_server(exe, repo, env, ["--no-projects", "--token", token])
        try:
            # Create worktree wt_conflict (will conflict with root) and wt_clean (clean feature).
            st, _, b1 = post_json(port, "/ui/v1/worktrees", {"name": "wt-conflict", "clean": True}, jauth)
            assert st == 200, (st, b1)
            wt_conflict = Path(json.loads(b1)["worktree"]["dir"])
            (wt_conflict / "shared.txt").write_text("worktree version\n")

            st, _, b2 = post_json(port, "/ui/v1/worktrees", {"name": "wt-feature", "clean": True}, jauth)
            assert st == 200, (st, b2)
            wt_feature = Path(json.loads(b2)["worktree"]["dir"])
            (wt_feature / "feature.txt").write_text("hello from feature\n")

            escape = wt_feature.parent / "escape-link"
            escape.symlink_to(unmanaged)

            # Boundary refusals: missing dir, root, unmanaged, symlink escape -> 400; nothing changes.
            for bad in ({}, {"dir": ""}, {"dir": str(repo.resolve())}, {"dir": str(unmanaged.resolve())}, {"dir": str(escape)}):
                st, hdrs, body = post_json(port, "/ui/v1/worktrees/merge", bad, jauth)
                assert st == 400 and hdrs.get("deprecation") == "true", (bad, st, hdrs, body)
            assert run_git(repo, env, "status", "--porcelain").strip() == ""
            assert not (repo / "ext.txt").exists()

            # Dirty root refusal -> 409 root_dirty; dirty root & source worktree untouched.
            (repo / "root-dirty.txt").write_text("do not lose\n")
            st, hdrs, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_feature)}, jauth)
            assert st == 409 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            err = json.loads(body)
            assert err["error"] == "root_dirty", err
            assert err["result"]["root_status"] and not err["result"]["root_status"].endswith("\n"), err
            assert (repo / "root-dirty.txt").read_text() == "do not lose\n"
            assert not (repo / "feature.txt").exists()
            assert wt_feature.exists() and (wt_feature / "feature.txt").read_text() == "hello from feature\n"
            (repo / "root-dirty.txt").unlink()

            # Conflict refusal -> 409 conflicts with clean root reset and recovery offer; repo clean & wt intact.
            (repo / "shared.txt").write_text("root version\n")
            run_git(repo, env, "add", "shared.txt")
            run_git(repo, env, "commit", "-m", "root change")
            root_head_before = run_git(repo, env, "rev-parse", "HEAD").strip()

            st, hdrs, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_conflict)}, jauth)
            assert st == 409 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            cbody = json.loads(body)
            assert cbody["error"] == "conflicts", cbody
            assert cbody["result"]["conflict_reset"] is True, cbody
            assert "shared.txt" in cbody["result"]["conflicts"], cbody
            assert cbody["recovery"]["kind"] == "conflict", cbody
            assert cbody["recovery"]["available"] is False, cbody
            assert cbody["recovery"].get("decline_message", "").startswith("Okay "), cbody["recovery"]
            assert "Source:" in cbody["recovery"].get("details", "") and "Conflicts: shared.txt" in cbody["recovery"].get("details", ""), cbody["recovery"]
            assert cbody["recovery"].get("title") == "Assisted Worktree Recovery", cbody["recovery"]
            assert cbody["recovery"].get("unavailable_reason"), cbody["recovery"]
            # Root is completely clean, unchanged, and no cherry-pick state remains.
            assert run_git(repo, env, "status", "--porcelain").strip() == ""
            assert (repo / "shared.txt").read_text() == "root version\n"
            assert run_git(repo, env, "rev-parse", "HEAD").strip() == root_head_before
            assert wt_conflict.exists() and (wt_conflict / "shared.txt").read_text() == "worktree version\n"

            # Clean merge with keep=true stages changes in root and preserves worktree.
            st, hdrs, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_feature), "keep": True}, jauth)
            assert st == 200 and hdrs.get("deprecation") == "true", (st, hdrs, body)
            mres = json.loads(body)
            assert mres["result"]["applied"] is True and mres["result"]["committed"] is False, mres
            assert mres["result"]["root_status"] and not mres["result"]["root_status"].endswith("\n"), mres
            assert mres["cleanup"]["removed"] is False, mres
            assert (repo / "feature.txt").read_text() == "hello from feature\n"
            assert wt_feature.exists()

            # Reset root cleanly so we can test commit=true + caller move + in-use cleanup skip.
            run_git(repo, env, "reset", "--hard", "HEAD")
            assert not (repo / "feature.txt").exists()

            db_path = data_dir / "sessions.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES('sess-caller', 401, 'Caller', 'caller', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(wt_feature.resolve()), str(wt_feature.resolve())),
                )
                conn.execute(
                    """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode, origin, cwd, worktree_dir, status, archived, created_at, updated_at)
                       VALUES('sess-bystander', 402, 'Bystander', 'bystander', 'ollama', 'ollama', 'tiny', 'chat', 'web', ?, ?, 'active', 0, '2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z')""",
                    (str(wt_feature.resolve()), str(wt_feature.resolve())),
                )
                conn.commit()
            finally:
                conn.close()

            st, _, body = post_json(
                port,
                "/ui/v1/worktrees/merge",
                {"dir": str(wt_feature), "commit": True, "message": "Land feature"},
                {**jauth, "X-Term-LLM-Session-ID": "sess-caller"},
            )
            assert st == 200, (st, body)
            mres = json.loads(body)
            assert mres["result"]["applied"] is True and mres["result"]["committed"] is True, mres
            assert mres["session"]["id"] == "sess-caller" and not mres["session"].get("worktree_dir"), mres
            # Bystander session kept worktree alive!
            assert mres["cleanup"]["removed"] is False, mres
            assert mres["cleanup"]["in_use"][0]["id"] == "sess-bystander", mres
            assert wt_feature.exists()
            assert (repo / "feature.txt").read_text() == "hello from feature\n"
            assert "Land feature" in run_git(repo, env, "log", "-1", "--pretty=%s")

            # Now create wt_cleanup with only caller bound -> merge removes worktree and moves caller to root.
            st, _, b3 = post_json(port, "/ui/v1/worktrees", {"name": "wt-cleanup", "clean": True}, jauth)
            assert st == 200, (st, b3)
            wt_cleanup = Path(json.loads(b3)["worktree"]["dir"])
            (wt_cleanup / "cleaned.txt").write_text("cleanup test\n")

            st, _, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_cleanup), "commit": True}, jauth)
            assert st == 200, (st, body)
            mres = json.loads(body)
            assert mres["result"]["applied"] is True and mres["cleanup"]["removed"] is True, mres
            assert not wt_cleanup.exists()
            assert (repo / "cleaned.txt").read_text() == "cleanup test\n"

            # Commit hooks on merge commit=true:
            # 1) Refusing pre-commit hook -> 500, changes stay staged in root, worktree is kept intact!
            st, _, b4 = post_json(port, "/ui/v1/worktrees", {"name": "wt-hooks", "clean": True}, jauth)
            assert st == 200, (st, b4)
            wt_half = Path(json.loads(b4)["worktree"]["dir"])
            (wt_half / "precious.txt").write_text("do not lose me\n")
            pre_commit = repo / ".git/hooks/pre-commit"
            pre_commit.write_text("#!/bin/sh\necho 'blocked by pre-commit' >&2\nexit 1\n")
            pre_commit.chmod(0o755)
            try:
                st, _, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_half), "commit": True}, jauth)
                assert st == 500, (st, body)
                assert wt_half.exists() and (wt_half / "precious.txt").read_text() == "do not lose me\n"
                assert (repo / "precious.txt").read_text() == "do not lose me\n"
                assert "A  precious.txt" in run_git(repo, env, "status", "--porcelain")
            finally:
                pre_commit.unlink(missing_ok=True)
                run_git(repo, env, "reset", "--hard", "HEAD")
                run_git(repo, env, "clean", "-fd")

            # 2) Passing commit-msg hook that rewrites the commit message -> 200 with rewritten message!
            commit_msg = repo / ".git/hooks/commit-msg"
            commit_msg.write_text("#!/bin/sh\necho 'rewritten-by-default-hook' > \"$1\"\n")
            commit_msg.chmod(0o755)
            try:
                st, _, body = post_json(
                    port,
                    "/ui/v1/worktrees/merge",
                    {"dir": str(wt_half), "commit": True, "keep": True, "message": "original msg"},
                    jauth,
                )
                assert st == 200, (st, body)
                assert run_git(repo, env, "log", "-1", "--pretty=%s").strip() == "rewritten-by-default-hook"
            finally:
                commit_msg.unlink(missing_ok=True)

            # 3) Custom core.hooksPath: honored on merge commit=true (both refusing and rewriting message).
            custom_hooks = tmp / "custom-hooks"
            custom_hooks.mkdir()
            custom_pre = custom_hooks / "pre-commit"
            custom_pre.write_text("#!/bin/sh\nexit 1\n")
            custom_pre.chmod(0o755)
            run_git(repo, env, "config", "core.hooksPath", str(custom_hooks))
            try:
                st, _, b5 = post_json(port, "/ui/v1/worktrees", {"name": "wt-custom-hook", "clean": True}, jauth)
                assert st == 200, (st, b5)
                wt_ch = Path(json.loads(b5)["worktree"]["dir"])
                (wt_ch / "custom_hook.txt").write_text("custom\n")
                # Refusing hook in custom core.hooksPath blocks commit and preserves worktree.
                st, _, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_ch), "commit": True}, jauth)
                assert st == 500, (st, body)
                assert wt_ch.exists() and (repo / "custom_hook.txt").read_text() == "custom\n"
                run_git(repo, env, "reset", "--hard", "HEAD")
                run_git(repo, env, "clean", "-fd")

                # Replace refusing pre-commit with rewriting commit-msg in custom core.hooksPath.
                custom_pre.unlink()
                custom_msg = custom_hooks / "commit-msg"
                custom_msg.write_text("#!/bin/sh\necho 'rewritten-by-custom-hooks-path' > \"$1\"\n")
                custom_msg.chmod(0o755)
                st, _, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_ch), "commit": True}, jauth)
                assert st == 200, (st, body)
                assert run_git(repo, env, "log", "-1", "--pretty=%s").strip() == "rewritten-by-custom-hooks-path"
                assert not wt_ch.exists()
            finally:
                run_git(repo, env, "config", "--unset", "core.hooksPath")

            # Fail-closed cleanup lookup: broken sessions.worktree_dir column -> merge succeeds with warning and KEEPS worktree!
            (wt_half / "failclosed.txt").write_text("fc\n")
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("ALTER TABLE sessions RENAME COLUMN worktree_dir TO worktree_dir_broken")
                conn.commit()
            finally:
                conn.close()
            try:
                st, _, body = post_json(port, "/ui/v1/worktrees/merge", {"dir": str(wt_half), "commit": True}, jauth)
                assert st == 200, (st, body)
                mres = json.loads(body)
                assert mres["result"]["applied"] is True and mres["cleanup"]["removed"] is False, mres
                assert mres.get("warning"), mres
                assert wt_half.exists() and (wt_half / "failclosed.txt").read_text() == "fc\n"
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

        # 3. Project-scoped merge (no Deprecation header) and cross-project refusal.
        repo2 = tmp / "repo-other-merge"
        repo2.mkdir()
        run_git(repo2, env, "init", "-b", "main")
        (repo2 / "other.txt").write_text("other\n")
        run_git(repo2, env, "add", "other.txt")
        run_git(repo2, env, "commit", "-m", "init other")

        proc, port = start_server(exe, repo, env, ["--projects", "--token", token])
        try:
            p1_id = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"][0]["id"]
            st, _, b = post_json(port, "/ui/v1/projects", {"path": str(repo2), "name": "OtherMerge"}, jauth)
            assert st == 201, (st, b)
            p2_id = json.loads(b)["project"]["id"]

            st, _, b = post_json(port, f"/ui/v1/projects/{p2_id}/worktrees", {"name": "p2-m", "clean": True}, jauth)
            assert st == 200, (st, b)
            p2_wt = Path(json.loads(b)["worktree"]["dir"])
            (p2_wt / "from-p2.txt").write_text("p2 data\n")

            # Cross-project merge refused -> 400; neither repo touched.
            st, _, body = post_json(port, f"/ui/v1/projects/{p1_id}/worktrees/merge", {"dir": str(p2_wt)}, jauth)
            assert st == 400, (st, body)
            assert not (repo / "from-p2.txt").exists() and not (repo2 / "from-p2.txt").exists() and p2_wt.exists()

            # Same-project merge succeeds without Deprecation header.
            st, hdrs, body = post_json(
                port, f"/ui/v1/projects/{p2_id}/worktrees/merge", {"dir": str(p2_wt), "commit": True}, jauth
            )
            assert st == 200 and "deprecation" not in hdrs, (st, hdrs, body)
            assert (repo2 / "from-p2.txt").read_text() == "p2 data\n" and not p2_wt.exists()
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()
