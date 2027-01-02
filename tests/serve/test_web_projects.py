#!/usr/bin/env python3
"""/v1/projects, /v1/projects/order, /v1/project-directories, and --projects/--no-projects flags."""

import http.client
import json
from pathlib import Path
import socket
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
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def req_json(port: int, method: str, path: str, payload, headers: dict):
    return request(port, method, path, json.dumps(payload).encode("utf-8"), headers)


def main():
    binary = sys.argv[1]
    token = "projects-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    # 1. --no-projects disables project mode even when config has serve.projects.enabled: true.
    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        cfg = Path(env["TERM_LLM_CONFIG"])
        cfg.write_text(cfg.read_text() + "serve:\n  projects:\n    enabled: true\n")
        proc, port = start_server(exe, home, env, ["--no-projects", "--token", token])
        try:
            st, _, body = request(port, "GET", "/ui/v1/capabilities", headers=auth)
            assert st == 200, (st, body)
            assert json.loads(body)["projects"]["enabled"] is False, body
            for method, path in (
                ("GET", "/ui/v1/projects"),
                ("POST", "/ui/v1/projects"),
                ("PATCH", "/ui/v1/projects/order"),
                ("GET", "/ui/v1/project-directories"),
                ("GET", "/ui/v1/projects/prj_missing"),
            ):
                st, _, body = request(port, method, path, b"{}" if method != "GET" else b"", jauth)
                assert st == 404, (method, path, st, body)
                assert json.loads(body)["error"]["code"] == "projects_disabled", body
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    # 2. --projects strict failure when sessions.enabled: false.
    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(binary, home)
        cfg = Path(env["TERM_LLM_CONFIG"])
        cfg.write_text(cfg.read_text() + "sessions:\n  enabled: false\n")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            strict_port = s.getsockname()[1]
        res = sp.run(
            [str(exe), "serve", "web", "--projects", "--no-auth", "--port", str(strict_port)],
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res.returncode != 0, (res.returncode, res.stdout, res.stderr)
        combined = (res.stdout + res.stderr).lower()
        assert "project" in combined or "session" in combined, combined

    # 3. Full --projects mode: bootstrap, CRUD, dry_run, duplicate, restore, order, directories, worktrees.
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

        ws = home / "workspace"
        ws.mkdir()
        boot_repo = ws / "boot-repo"
        boot_repo.mkdir()
        run_git(boot_repo, env, "init", "-b", "main")
        (boot_repo / "README.md").write_text("boot\n")
        run_git(boot_repo, env, "add", "README.md")
        run_git(boot_repo, env, "commit", "-m", "init")

        dir_alpha = ws / "alpha-dir"
        dir_alpha.mkdir()
        (ws / ".hidden-dir").mkdir()
        (ws / "regular-file.txt").write_text("not a dir\n")

        repo_beta = ws / "z-beta-repo"
        repo_beta.mkdir()
        run_git(repo_beta, env, "init", "-b", "main")
        (repo_beta / "sub").mkdir()
        (repo_beta / "sub" / "f.txt").write_text("beta\n")
        run_git(repo_beta, env, "add", ".")
        run_git(repo_beta, env, "commit", "-m", "init beta")

        proc, port = start_server(exe, boot_repo, env, ["--projects", "--token", token])
        try:
            # Auth checks (unauthenticated must be denied with 401).
            for method, path in (
                ("GET", "/ui/v1/projects"),
                ("POST", "/ui/v1/projects"),
                ("PATCH", "/ui/v1/projects/order"),
                ("GET", "/ui/v1/project-directories"),
            ):
                st, _, _ = request(port, method, path, b"{}" if method != "GET" else b"")
                assert st == 401, (method, path, st)

            # Capabilities keeps projects.enabled=false until response turns honor project_id
            # so browser chat does not break.
            st, _, body = request(port, "GET", "/ui/v1/capabilities", headers=auth)
            assert st == 200 and json.loads(body)["projects"]["enabled"] is False, body

            # Bootstrap project exists automatically.
            st, _, body = request(port, "GET", "/ui/v1/projects", headers=auth)
            assert st == 200, (st, body)
            listed = json.loads(body)["data"]
            assert len(listed) == 1, listed
            boot = listed[0]
            assert boot["is_bootstrap"] is True, boot
            assert boot["git"] is True and boot["available"] is True, boot
            assert Path(boot["canonical_dir"]).resolve() == boot_repo.resolve(), boot
            assert boot["sort_order"] == 1, boot

            # dry_run=1 previews without creating.
            st, _, body = req_json(port, "POST", "/ui/v1/projects?dry_run=1", {"path": str(dir_alpha)}, jauth)
            assert st == 200, (st, body)
            dry = json.loads(body)
            assert Path(dry["canonical_dir"]).resolve() == dir_alpha.resolve(), dry
            assert dry["default_name"] == "alpha-dir" and dry["git"] is False, dry
            assert "project" not in dry and not dry.get("duplicate"), dry
            assert len(json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"]) == 1

            # Create alpha (non-Git) and verify 201 + duplicate 409.
            st, _, body = req_json(port, "POST", "/ui/v1/projects", {"path": str(dir_alpha), "name": "Alpha"}, jauth)
            assert st == 201, (st, body)
            alpha = json.loads(body)["project"]
            assert alpha["name"] == "Alpha" and alpha["git"] is False and alpha["sort_order"] == 2, alpha

            st, _, body = req_json(port, "POST", "/ui/v1/projects", {"path": str(dir_alpha), "name": "Dup"}, jauth)
            assert st == 409, (st, body)
            dup = json.loads(body)
            assert dup["error"]["code"] == "project_duplicate", dup
            assert dup["existing_project_id"] == alpha["id"], dup

            # Validation failures -> 400.
            for bad in (
                {"path": "relative/path"},
                {"path": "~/home"},
                {"path": "$HOME/x"},
                {"path": "/"},
                {"path": str(ws / "regular-file.txt")},
                {"path": str(ws / "missing-dir")},
                {"path": str(dir_alpha), "unknown_field": 1},
            ):
                st, _, body = req_json(port, "POST", "/ui/v1/projects", bad, jauth)
                assert st == 400, (bad, st, body)

            # Subdirectory inside Git repo canonicalizes to repo_beta root.
            st, _, body = req_json(port, "POST", "/ui/v1/projects", {"path": str(repo_beta / "sub")}, jauth)
            assert st == 201, (st, body)
            beta = json.loads(body)["project"]
            assert Path(beta["canonical_dir"]).resolve() == repo_beta.resolve(), beta
            assert beta["name"] == "z-beta-repo" and beta["git"] is True and beta["sort_order"] == 3, beta

            # GET /v1/projects/{id} and 404 on unknown.
            st, _, body = request(port, "GET", f"/ui/v1/projects/{alpha['id']}", headers=auth)
            assert st == 200 and json.loads(body)["id"] == alpha["id"], (st, body)
            st, _, body = request(port, "GET", "/ui/v1/projects/prj_nope", headers=auth)
            assert st == 404 and json.loads(body)["error"]["code"] == "project_not_found", (st, body)

            # PATCH /v1/projects/{id}: reject disallowed fields, rename, archive.
            st, _, body = req_json(port, "PATCH", f"/ui/v1/projects/{alpha['id']}", {"path": "/tmp"}, jauth)
            assert st == 400, (st, body)
            st, _, body = req_json(port, "PATCH", f"/ui/v1/projects/{alpha['id']}", {}, jauth)
            assert st == 400, (st, body)

            st, _, body = req_json(
                port, "PATCH", f"/ui/v1/projects/{alpha['id']}", {"name": "Alpha Renamed", "archived": True}, jauth
            )
            assert st == 200, (st, body)
            patched = json.loads(body)
            assert patched["name"] == "Alpha Renamed" and patched.get("archived_at"), patched

            # Active list hides archived alpha; include_archived=1 shows it.
            active = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"]
            assert [p["id"] for p in active] == [boot["id"], beta["id"]], active
            with_arch = json.loads(request(port, "GET", "/ui/v1/projects?include_archived=1", headers=auth)[2])["data"]
            assert len(with_arch) == 3, with_arch

            # PATCH /v1/projects/order: method/content-type/validation/404 checks.
            st, hdrs, _ = req_json(port, "POST", "/ui/v1/projects/order", {"project_ids": [boot["id"]]}, jauth)
            assert st == 405 and hdrs.get("allow") == "PATCH", (st, hdrs)
            st, _, _ = request(
                port, "PATCH", "/ui/v1/projects/order", b'{"project_ids":[]}', {**auth, "Content-Type": "text/plain"}
            )
            assert st == 415, st
            for bad_order in (
                {"project_ids": []},
                {"project_ids": [boot["id"], boot["id"]]},
                {"project_ids": [""]},
                {"project_ids": [boot["id"]], "extra": 1},
            ):
                st, _, body = req_json(port, "PATCH", "/ui/v1/projects/order", bad_order, jauth)
                assert st == 400, (bad_order, st, body)
            st, _, body = req_json(port, "PATCH", "/ui/v1/projects/order", {"project_ids": ["prj_missing"]}, jauth)
            assert st == 404 and json.loads(body)["error"]["code"] == "project_not_found", (st, body)

            # Reorder active [beta, boot] while archived alpha stays at rank 2!
            st, _, body = req_json(
                port, "PATCH", "/ui/v1/projects/order", {"project_ids": [beta["id"], boot["id"]]}, jauth
            )
            assert st == 200, (st, body)
            positions = json.loads(body)["projects"]
            assert positions == [
                {"id": beta["id"], "sort_order": 1},
                {"id": alpha["id"], "sort_order": 2},
                {"id": boot["id"], "sort_order": 3},
            ], positions

            active_after = json.loads(request(port, "GET", "/ui/v1/projects", headers=auth)[2])["data"]
            assert [p["id"] for p in active_after] == [beta["id"], boot["id"]], active_after

            # Re-registering archived dir_alpha restores it cleanly!
            st, _, body = req_json(
                port, "POST", "/ui/v1/projects", {"path": str(dir_alpha), "name": "Alpha Restored"}, jauth
            )
            assert st == 201, (st, body)
            restored = json.loads(body)
            assert restored.get("restored") is True and restored.get("duplicate") is True, restored
            assert restored["project"]["id"] == alpha["id"], restored
            assert restored["project"]["name"] == "Alpha Restored", restored
            assert not restored["project"].get("archived_at"), restored

            # GET /v1/project-directories: browse workspace, git-first sorting, show_hidden, existing_project_id, 403 outside roots.
            st, hdrs, _ = request(port, "POST", "/ui/v1/project-directories", b"", auth)
            assert st == 405 and hdrs.get("allow") == "GET", (st, hdrs)

            st, _, body = request(
                port, "GET", f"/ui/v1/project-directories?path={quote(str(ws), safe='')}", headers=auth
            )
            assert st == 200, (st, body)
            listing = json.loads(body)
            assert Path(listing["path"]).resolve() == ws.resolve(), listing
            assert Path(listing["home"]).resolve() == home.resolve(), listing
            assert listing["breadcrumbs"][0] == {"label": "/", "path": "/"}, listing["breadcrumbs"]
            names = [e["name"] for e in listing["entries"]]
            # Git dirs (boot-repo, z-beta-repo) sort before non-Git (alpha-dir); hidden dir excluded.
            assert names == ["boot-repo", "z-beta-repo", "alpha-dir"], listing["entries"]
            assert listing["entries"][0]["git"] is True and listing["entries"][0]["existing_project_id"] == boot["id"]
            assert listing["entries"][1]["git"] is True and listing["entries"][1]["existing_project_id"] == beta["id"]
            assert "git" not in listing["entries"][2] and listing["entries"][2]["existing_project_id"] == alpha["id"]

            st, _, body = request(
                port, "GET", f"/ui/v1/project-directories?path={quote(str(ws), safe='')}&show_hidden=1", headers=auth
            )
            assert st == 200, (st, body)
            hidden_names = [e["name"] for e in json.loads(body)["entries"]]
            assert ".hidden-dir" in hidden_names, hidden_names

            # Boundary rejections: relative -> 400, missing -> 404, outside allowed browse roots -> 403.
            st, _, _ = request(port, "GET", "/ui/v1/project-directories?path=rel", headers=auth)
            assert st == 400, st
            st, _, _ = request(
                port, "GET", f"/ui/v1/project-directories?path={quote(str(ws / 'no-such-dir'), safe='')}", headers=auth
            )
            assert st == 404, st
            st, _, body = request(port, "GET", "/ui/v1/project-directories?path=%2Fetc", headers=auth)
            assert st == 403 and json.loads(body)["error"]["code"] == "directory_unavailable", (st, body)

            # Project-scoped read-only worktrees (no Deprecation header on project route; 409 on non-Git project).
            st, hdrs, body = request(port, "GET", f"/ui/v1/projects/{boot['id']}/worktrees", headers=auth)
            assert st == 200, (st, body)
            assert "deprecation" not in hdrs, hdrs
            assert json.loads(body)["worktrees"][0]["root"] is True, body

            st, _, body = request(port, "GET", f"/ui/v1/projects/{alpha['id']}/worktrees", headers=auth)
            assert st == 409 and json.loads(body)["error"]["code"] == "worktrees_unavailable", (st, body)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    main()
