#!/usr/bin/env python3
"""POST /v1/mentions/search: auth, methods, UTF-16 cursors, fuzzy matching, caps, env disable, and git/worktree scoping."""

import http.client
import json
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import time

from web_fixture import Web, setup


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def post_json(w, path, payload, headers):
    return w.request("POST", path, json.dumps(payload).encode("utf-8"), headers)


def run_git(repo: Path, *args: str):
    env = {
        "HOME": str(repo.parent),
        "PATH": "/usr/bin:/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = sp.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"
    return res.stdout


def main():
    binary = sys.argv[1]
    token = "mentions-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. Non-git workspace: auth, method, content-type, UTF-16 emoji cursor, split surrogate,
    #    email ignored, file/dir kinds, insert_text quoting, segments, and 10-item cap.
    w = Web(binary, "--token", token, auth=True)
    (w.home / "types.go").write_text("package example\n")
    (w.home / "typed").mkdir()
    (w.home / "typed" / "inside.txt").write_text("inside\n")
    (w.home / "my dir").mkdir()
    (w.home / "my dir" / "space file.txt").write_text("spaced\n")
    for i in range(15):
        (w.home / f"file-{i:02d}.txt").write_text(f"file {i}\n")

    with w:
        # Unauthenticated denied.
        st, _, _ = w.request(
            "POST",
            "/ui/v1/mentions/search",
            json.dumps({"text": "@typ", "cursor_utf16": 4}).encode(),
            {"Content-Type": "application/json"},
        )
        assert st == 401, st

        # Wrong method -> 405 with Allow: POST.
        st, hdrs, _ = w.get("/ui/v1/mentions/search", headers=auth)
        assert st == 405, st
        assert "POST" in hdrs.get("allow", ""), hdrs

        # Wrong Content-Type -> 415.
        st, _, _ = w.request("POST", "/ui/v1/mentions/search", b"{}", {**auth, "Content-Type": "text/plain"})
        assert st == 415, st

        # Invalid JSON -> 400.
        st, _, _ = w.request("POST", "/ui/v1/mentions/search", b"{bad", jauth)
        assert st == 400, st

        # Split UTF-16 surrogate pair -> 400.
        st, _, body = post_json(w, "/ui/v1/mentions/search", {"text": "😀 @a", "cursor_utf16": 1}, jauth)
        assert st == 400, (st, body)
        assert b"surrogate" in body.lower(), body

        # Out-of-range cursor -> 400.
        st, _, _ = post_json(w, "/ui/v1/mentions/search", {"text": "@a", "cursor_utf16": 99}, jauth)
        assert st == 400, st
        st, _, _ = post_json(w, "/ui/v1/mentions/search", {"text": "@a", "cursor_utf16": -1}, jauth)
        assert st == 400, st

        # Email address is ignored (active: false, items: []).
        st, _, body = post_json(
            w,
            "/ui/v1/mentions/search",
            {"text": "me@example.com", "cursor_utf16": utf16_len("me@example.com")},
            jauth,
        )
        assert st == 200, (st, body)
        data = json.loads(body)
        assert data["active"] is False and data["items"] == [], data

        # Emoji prefix + shared parser/matcher/insertion/segments.
        text = "😀 inspect @typ"
        st, _, body = post_json(
            w,
            "/ui/v1/mentions/search",
            {"text": text, "cursor_utf16": utf16_len(text)},
            jauth,
        )
        assert st == 200, (st, body)
        data = json.loads(body)
        assert data["active"] is True, data
        tok = data["token"]
        assert tok["query"] == "typ", tok
        assert tok["start_utf16"] == utf16_len("😀 inspect "), tok
        assert tok["end_utf16"] == utf16_len(text), tok
        assert tok["quoted"] is False, tok
        by_path = {item["path"]: item for item in data["items"]}
        assert "types.go" in by_path and "typed" in by_path, by_path
        assert by_path["types.go"]["kind"] == "file" and by_path["types.go"]["insert_text"] == "@types.go", by_path["types.go"]
        assert by_path["typed"]["kind"] == "directory" and by_path["typed"]["insert_text"] == "@typed/", by_path["typed"]
        assert any(seg["matched"] for seg in by_path["types.go"]["segments"]), by_path["types.go"]

        # Quoted path with spaces returns @"..." insert_text.
        qtext = '@"space'
        st, _, body = post_json(
            w,
            "/ui/v1/mentions/search",
            {"text": qtext, "cursor_utf16": utf16_len(qtext)},
            jauth,
        )
        assert st == 200, (st, body)
        qdata = json.loads(body)
        assert qdata["active"] is True and qdata["token"]["quoted"] is True, qdata
        qpaths = {item["path"]: item for item in qdata["items"]}
        assert "my dir/space file.txt" in qpaths, qpaths
        assert qpaths["my dir/space file.txt"]["insert_text"] == '@"my dir/space file.txt"', qpaths["my dir/space file.txt"]

        # Results capped at 10 even when limit=999.
        st, _, body = post_json(
            w,
            "/ui/v1/mentions/search",
            {"text": "@file", "cursor_utf16": 5, "limit": 999},
            jauth,
        )
        assert st == 200, (st, body)
        cdata = json.loads(body)
        assert len(cdata["items"]) == 10, len(cdata["items"])

        # Explicit worktree_dir in non-git project -> 400.
        st, _, body = post_json(
            w,
            "/ui/v1/mentions/search",
            {"text": "@typ", "cursor_utf16": 4, "worktree_dir": "/tmp"},
            jauth,
        )
        assert st == 400, (st, body)

    # 2. TERM_LLM_AT_MENTIONS=0 disables search cleanly.
    w_off = Web(binary, "--token", token, auth=True)
    w_off.env["TERM_LLM_AT_MENTIONS"] = "0"
    (w_off.home / "types.go").write_text("package example\n")
    with w_off:
        st, _, body = post_json(w_off, "/ui/v1/mentions/search", {"text": "@typ", "cursor_utf16": 4}, jauth)
        assert st == 200, (st, body)
        data = json.loads(body)
        assert data["active"] is False and data["items"] == [], data

    # 3. Git repository: respects .gitignore and rejects untrusted worktree_dir.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        repo = root / "repo"
        repo.mkdir()
        run_git(repo, "init")
        (repo / ".gitignore").write_text("ignored.txt\n")
        (repo / "tracked.go").write_text("package repo\n")
        (repo / "ignored.txt").write_text("secret ignored\n")
        run_git(repo, "add", ".gitignore", "tracked.go")
        run_git(repo, "commit", "-m", "init")

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = sp.Popen(
            [exe, "serve", "web", "--token", token, "--port", str(port)],
            cwd=repo,
            env=env,
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
        )
        try:
            for _ in range(150):
                if proc.poll() is not None:
                    raise AssertionError(proc.stdout.read()[:400])
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.02)

            def req(payload):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
                try:
                    conn.request("POST", "/ui/v1/mentions/search", json.dumps(payload).encode(), jauth)
                    r = conn.getresponse()
                    return r.status, r.read()
                finally:
                    conn.close()

            st, body = req({"text": "@tracked", "cursor_utf16": 8})
            assert st == 200, (st, body)
            paths = [i["path"] for i in json.loads(body)["items"]]
            assert "tracked.go" in paths, paths

            st, body = req({"text": "@ignored", "cursor_utf16": 8})
            assert st == 200, (st, body)
            paths = [i["path"] for i in json.loads(body)["items"]]
            assert "ignored.txt" not in paths, paths

            # Untrusted worktree_dir outside managed root -> 400.
            st, body = req({"text": "@tracked", "cursor_utf16": 8, "worktree_dir": str(home)})
            assert st == 400, (st, body)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()


if __name__ == "__main__":
    main()
