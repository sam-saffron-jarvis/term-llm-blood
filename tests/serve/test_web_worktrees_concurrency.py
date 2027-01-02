#!/usr/bin/env python3
"""Concurrent worktree mutations on the same repository (including across two servers) are refused with 409.

Note: This test intentionally fails on Go term-llm because Go guards worktree
mutations with an in-process mutex only, whereas Blood locks
`<git-common-dir>/term-llm-worktree-mutation.lock` via flock and also refuses a
second concurrent mutation from another server process.
"""

import http.client
import json
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import threading
import time
from urllib.parse import quote

from web_fixture import setup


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


def request(port: int, method: str, path: str, body: bytes = b"", headers: dict | None = None, timeout: float = 15):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def post_json(port: int, path: str, payload: dict, headers: dict, timeout: float = 15):
    return request(port, "POST", path, json.dumps(payload).encode(), headers, timeout=timeout)


def main():
    binary = sys.argv[1]
    token = "wt-concurrency-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home1 = tmp / "home1"
        home2 = tmp / "home2"
        home1.mkdir()
        home2.mkdir()
        exe, env1 = setup(binary, home1)
        _, env2 = setup(binary, home2)
        for e, h in ((env1, home1), (env2, home2)):
            e["XDG_DATA_HOME"] = str(h / ".local/share")
            e["GIT_AUTHOR_NAME"] = "Test"
            e["GIT_AUTHOR_EMAIL"] = "test@example.com"
            e["GIT_COMMITTER_NAME"] = "Test"
            e["GIT_COMMITTER_EMAIL"] = "test@example.com"

        # Share XDG_DATA_HOME between both servers so both see the same managed worktree bucket.
        env2["XDG_DATA_HOME"] = env1["XDG_DATA_HOME"]

        repo1 = tmp / "repo-one"
        repo1.mkdir()
        run_git(repo1, env1, "init", "-b", "main")
        (repo1 / "base.txt").write_text("base1\n")
        run_git(repo1, env1, "add", "base.txt")
        run_git(repo1, env1, "commit", "-m", "init1")

        repo2 = tmp / "repo-two"
        repo2.mkdir()
        run_git(repo2, env2, "init", "-b", "main")
        (repo2 / "base2.txt").write_text("base2\n")
        run_git(repo2, env2, "add", "base2.txt")
        run_git(repo2, env2, "commit", "-m", "init2")

        entered = tmp / "entered.flag"
        release = tmp / "release.flag"
        setup_script = tmp / "slow_setup.sh"
        setup_script.write_text(
            f"#!/bin/sh\n"
            f"touch '{entered}'\n"
            f"i=0\n"
            f"while [ ! -f '{release}' ] && [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done\n"
        )
        setup_script.chmod(0o755)
        env1_slow = {**env1, "TERM_LLM_WORKTREE_SETUP": str(setup_script)}

        # Start Server 1 (slow setup) and Server 2 (normal) on the SAME repo1, plus Server 3 on repo2.
        proc1, port1 = start_server(exe, repo1, env1_slow, ["--no-projects", "--token", token])
        proc2, port2 = start_server(exe, repo1, env2, ["--no-projects", "--token", token])
        proc3, port3 = start_server(exe, repo2, env2, ["--no-projects", "--token", token])
        try:
            # Pre-create a managed worktree wt_existing on repo1 via Server 2 (no slow setup).
            st, _, b = post_json(port2, "/ui/v1/worktrees", {"name": "wt-existing", "clean": True}, jauth)
            assert st == 200, (st, b)
            wt_existing = Path(json.loads(b)["worktree"]["dir"])
            (wt_existing / "from-existing.txt").write_text("existing data\n")

            # Make repo1 dirty and start a slow dirty create on Server 1 in the background.
            (repo1 / "dirty.txt").write_text("moving out\n")
            slow_result: dict = {}

            def run_slow_create():
                try:
                    st_s, _, body_s = post_json(
                        port1, "/ui/v1/worktrees", {"name": "wt-slow", "clean": False}, jauth, timeout=20
                    )
                    slow_result["status"] = st_s
                    slow_result["body"] = body_s
                except Exception as exc:
                    slow_result["exc"] = exc

            t = threading.Thread(target=run_slow_create, daemon=True)
            t.start()

            deadline = time.monotonic() + 10
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert entered.exists(), f"slow create did not enter setup script: {slow_result}"

            # While Server 1 holds repo1's mutation lock, EVERY mutating operation on repo1 via Server 2
            # MUST be refused with 409 "root checkout has an active worktree mutation" and change nothing!
            st, _, body = post_json(port2, "/ui/v1/worktrees", {"name": "wt-race", "clean": False}, jauth)
            assert st == 409 and b"root checkout has an active worktree mutation" in body, (st, body)

            st, _, body = request(
                port2, "DELETE", f"/ui/v1/worktrees?dir={quote(str(wt_existing), safe='')}&force=1", headers=auth
            )
            assert st == 409 and b"root checkout has an active worktree mutation" in body, (st, body)
            assert wt_existing.exists() and (wt_existing / "from-existing.txt").read_text() == "existing data\n"

            st, _, body = post_json(port2, "/ui/v1/worktrees/merge", {"dir": str(wt_existing)}, jauth)
            assert st == 409 and b"root checkout has an active worktree mutation" in body, (st, body)
            assert not (repo1 / "from-existing.txt").exists()

            st, _, body = post_json(
                port2, "/ui/v1/worktrees/promote", {"dir": str(wt_existing), "branch": "race-branch"}, jauth
            )
            assert st == 409 and b"root checkout has an active worktree mutation" in body, (st, body)
            assert "race-branch" not in run_git(repo1, env2, "branch", "--list")

            # Meanwhile, a mutation on an UNRELATED repository (repo2 on Server 3) MUST NOT be blocked!
            (repo2 / "dirty2.txt").write_text("parallel repo2\n")
            st, _, body = post_json(port3, "/ui/v1/worktrees", {"name": "wt-repo2", "clean": False}, jauth)
            assert st == 200, (st, body)
            wt_repo2 = Path(json.loads(body)["worktree"]["dir"])
            assert (wt_repo2 / "dirty2.txt").read_text() == "parallel repo2\n"

            # Release Server 1's slow create -> completes with 200 and releases repo1's lock!
            release.write_text("go\n")
            t.join(timeout=15)
            assert "exc" not in slow_result and slow_result.get("status") == 200, slow_result

            # Now repo1's lock is free: Server 2 can merge wt_existing cleanly!
            st, _, body = post_json(port2, "/ui/v1/worktrees/merge", {"dir": str(wt_existing), "commit": True}, jauth)
            assert st == 200, (st, body)
            assert (repo1 / "from-existing.txt").read_text() == "existing data\n"
            assert not wt_existing.exists()
        finally:
            release.write_text("go\n")
            for p in (proc1, proc2, proc3):
                p.terminate()
                try:
                    p.wait(timeout=5)
                except sp.TimeoutExpired:
                    p.kill()
                    p.wait()


if __name__ == "__main__":
    main()
