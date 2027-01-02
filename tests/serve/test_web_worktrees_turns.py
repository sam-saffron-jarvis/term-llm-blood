#!/usr/bin/env python3
"""Turns after worktree switch: file tools, shell, skills, @ search, restart, isolation, deleted worktree, and fail-closed switch."""

import json
from pathlib import Path
import secrets
import sqlite3
import subprocess as sp
import sys
import urllib.error
import urllib.parse
import urllib.request

from test_web_agent_controls import events, request
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from web_agent_fixture import Fixture


def run_git(cwd: Path, env: dict, *args: str) -> str:
    res = sp.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=15)
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"
    return res.stdout


def write_skill(root: Path, name: str, marker: str):
    d = root / ".skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Skill for {marker}\n---\nInstruction marker: {marker}\n"
    )


def enable_project_skills(fx: Fixture):
    cfg = Path(fx.config)
    text = cfg.read_text()
    if "skills:" not in text:
        cfg.write_text(text + "\nskills:\n  enabled: true\n  include_project_skills: true\n")


def api(server_url: str, token: str, method: str, path: str, body=None, sid: str = ""):
    hdrs = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Term-LLM-UI-Version": "test",
    }
    if sid:
        hdrs["session-id"] = sid
        hdrs["X-Term-LLM-Session-ID"] = sid
    req = urllib.request.Request(
        server_url + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers=hdrs,
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


def session_binding(db_path: Path, sid: str) -> tuple[str, str]:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT COALESCE(cwd,''), COALESCE(worktree_dir,'') FROM sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        assert row is not None, sid
        return row[0], row[1]
    finally:
        conn.close()


def main():
    binary = str(Path(sys.argv[1]).resolve())

    # Scripted queue of tool call plans per turn; each element is a list of (tool_name, args).
    plans: list[list[tuple[str, dict]]] = []
    plan_step = {"idx": 0}

    def handle(body, i):
        if not plans:
            return "DONE"
        steps = plans[0]
        step = plan_step["idx"]
        if step < len(steps):
            name, args = steps[step]
            plan_step["idx"] = step + 1
            return ("tool", f"call_{i}", name, args)
        plans.pop(0)
        plan_step["idx"] = 0
        return "DONE"

    with ScriptedProvider(handle) as peer, Fixture(
        enabled=("read_file", "write_file", "edit_file", "glob", "grep", "shell")
    ) as fx:
        write_provider_config(fx, peer)
        enable_project_skills(fx)
        ws = Path(fx.workspace).resolve()
        db_path = Path(fx.root) / "sessions.db"
        git_env = {
            **fx.env,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        (ws / "root_only.txt").write_text("from-root\n")
        write_skill(ws, "root-skill", "ROOT_MARKER")
        run_git(ws, git_env, "init", "-b", "main")
        run_git(ws, git_env, "add", "-A")
        run_git(ws, git_env, "commit", "-m", "init")

        outside_dir = fx.root / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "secret.txt").write_text("outside\n")

        unmanaged_wt = fx.root / "unmanaged-wt"
        run_git(ws, git_env, "worktree", "add", "--detach", str(unmanaged_wt), "HEAD")

        def start():
            return launch_unpinned(
                fx, binary, ["--default-agent", "developer", "--yolo", "--no-projects"], auth=True
            )

        proc, log, server = start()

        def run_turn(tool_steps: list[tuple[str, dict]], sid: str = "", prompt: str = "go", allow_fail: bool = False):
            plans.clear()
            plans.append(list(tool_steps))
            plan_step["idx"] = 0
            start_req = len(peer.requests)
            cid = "p-" + secrets.token_hex(4)
            body = {
                "stream": True,
                "include_server_tools": True,
                "agent": "developer",
                "client_message_id": cid,
                "input": [{"type": "message", "role": "user", "content": prompt, "client_message_id": cid}],
            }
            with request(
                server, "POST", "/v1/responses", token=fx.token, payload=body, **({"sid": sid} if sid else {})
            ) as (_, resp):
                got_sid = resp.headers["X-Session-ID"]
                evs = [e for e in events(resp) if isinstance(e, dict)]
                if allow_fail:
                    assert evs and evs[-1]["type"] in ("response.completed", "response.failed"), evs[-3:]
                else:
                    assert evs and evs[-1]["type"] == "response.completed", evs[-3:]
            reqs = peer.requests[start_req:]
            tool_outputs: list[str] = []
            if reqs:
                last_msgs = reqs[-1].get("messages", [])
                user_idxs = [idx for idx, m in enumerate(last_msgs) if m.get("role") == "user"]
                if user_idxs:
                    u_idx = max(user_idxs)
                    tool_outputs = [m.get("content", "") for m in last_msgs[u_idx + 1 :] if m.get("role") == "tool"]
            return got_sid, reqs, tool_outputs, evs[-1]["type"]

        def session_skill_names(sid: str) -> set[str]:
            st, data = api(server.url, fx.token, "GET", f"/v1/sessions/{sid}/skills", None, sid)
            assert st == 200, (st, data)
            return {s["name"] for s in data.get("skills", [])}

        def mention_paths(sid: str, query: str) -> list[str]:
            text = f"@{query}"
            st, data = api(
                server.url,
                fx.token,
                "POST",
                "/v1/mentions/search",
                {"text": text, "cursor_utf16": len(text), "limit": 10},
                sid,
            )
            assert st == 200, (st, data)
            return [item["path"] for item in data.get("items", [])]

        try:
            # Create managed worktree with distinct file & project skill.
            st, created = api(server.url, fx.token, "POST", "/v1/worktrees", {"name": "wt1", "clean": True})
            assert st == 200, (st, created)
            wt = Path(created["worktree"]["dir"]).resolve()
            (wt / "root_only.txt").unlink()
            (wt / "wt_only.txt").write_text("from-worktree\n")
            (wt / ".skills/root-skill/SKILL.md").unlink()
            (wt / ".skills/root-skill").rmdir()
            write_skill(wt, "wt-skill", "WT_MARKER")

            # 1. Before switch (in root): file tools, shell, root->wt write refusal, skills, @ search.
            sid, _, outs, _ = run_turn(
                [
                    ("read_file", {"path": "root_only.txt"}),
                    ("write_file", {"path": "written_root.txt", "content": "r1\n"}),
                    ("shell", {"command": "pwd", "description": "pwd"}),
                ]
            )
            assert "from-root" in outs[0], outs
            assert (ws / "written_root.txt").read_text() == "r1\n"
            assert not (wt / "written_root.txt").exists()
            assert str(ws) in outs[2], outs
            run_turn(
                [("write_file", {"path": str(wt / "escape_from_root.txt"), "content": "nope\n"})],
                sid=sid,
                allow_fail=True,
            )
            assert not (wt / "escape_from_root.txt").exists(), "root chat must not write into worktree"
            assert "root-skill" in session_skill_names(sid) and "wt-skill" not in session_skill_names(sid)
            assert "root_only.txt" in mention_paths(sid, "root_only")
            assert "wt_only.txt" not in mention_paths(sid, "wt_only")

            # 2. Switch to worktree -> 200.
            st, sw = api(server.url, fx.token, "POST", "/v1/worktrees/switch", {"dir": str(wt)}, sid)
            assert st == 200, (st, sw)
            assert Path(sw["worktree_dir"]).resolve() == wt

            # 3. After switch (before restart): file tools (read/write/edit/glob/grep), shell,
            #    wt->root write/read refusal, sessions.db write refusal, skills, skill invoke, @ search.
            _, reqs, outs, _ = run_turn(
                [
                    ("read_file", {"path": "wt_only.txt"}),
                    ("write_file", {"path": "written_wt.txt", "content": "w1\n"}),
                    ("edit_file", {"path": "written_wt.txt", "old_text": "w1", "new_text": "w2"}),
                    ("glob", {"pattern": "*.txt"}),
                    ("grep", {"pattern": "from-worktree"}),
                    ("shell", {"command": "pwd", "description": "pwd"}),
                ],
                sid=sid,
            )
            assert "from-worktree" in outs[0], outs
            assert (wt / "written_wt.txt").read_text() == "w2\n"
            assert not (ws / "written_wt.txt").exists()
            assert "wt_only.txt" in outs[3], outs
            assert "from-worktree" in outs[4], outs
            assert str(wt) in outs[5], outs
            sys_msgs = [m.get("content", "") for m in reqs[0].get("messages", []) if m.get("role") == "system"]
            assert any("wt-skill" in s for s in sys_msgs), sys_msgs
            assert not any("root-skill" in s for s in sys_msgs), sys_msgs

            # The checkout lives under ~/.local/share/term-llm, but that only opens the
            # checkout itself: a private data folder inside it stays protected.
            nested = wt / ".local/share/term-llm"
            nested.mkdir(parents=True)
            (nested / "private.txt").write_text("NESTED_PRIVATE\n")
            for name, args in (
                ("read_file", {"path": ".local/share/term-llm/private.txt"}),
                ("grep", {"pattern": "NESTED_PRIVATE", "path": "."}),
            ):
                _, _, outs, _ = run_turn([(name, args)], sid=sid, allow_fail=True)
                assert not any("NESTED_PRIVATE\n" in o or "private.txt:" in o for o in outs), (name, outs)
            (nested / "private.txt").unlink()

            # Cross-boundary isolation: worktree chat must not write root, read root, or touch sessions.db.
            run_turn(
                [("write_file", {"path": str(ws / "escape_from_wt.txt"), "content": "nope\n"})],
                sid=sid,
                allow_fail=True,
            )
            assert not (ws / "escape_from_wt.txt").exists(), "worktree chat must not write into root"
            _, _, r_outs, _ = run_turn(
                [("read_file", {"path": str(ws / "root_only.txt")})],
                sid=sid,
                allow_fail=True,
            )
            assert not any("from-root" in o for o in r_outs), f"worktree chat must not read root: {r_outs}"
            run_turn(
                [("write_file", {"path": str(db_path), "content": "nope"})],
                sid=sid,
                allow_fail=True,
            )
            assert db_path.exists() and db_path.stat().st_size > 100

            skills_after = session_skill_names(sid)
            assert "wt-skill" in skills_after and "root-skill" not in skills_after, skills_after
            assert "wt_only.txt" in mention_paths(sid, "wt_only")
            assert "root_only.txt" not in mention_paths(sid, "root_only")

            # Invoke worktree-only skill via POST /v1/sessions/{sid}/skills/invoke.
            plans.clear()
            plans.append([("shell", {"command": "pwd", "description": "pwd-skill"})])
            plan_step["idx"] = 0
            start_req = len(peer.requests)
            st, inv = api(
                server.url,
                fx.token,
                "POST",
                f"/v1/sessions/{sid}/skills/invoke",
                {"name": "wt-skill", "arguments": "check"},
                sid,
            )
            assert st == 202, (st, inv)
            # Wait for the accepted skill run to finish by draining its events stream.
            with request(server, "GET", inv["events_url"], token=fx.token, sid=sid) as (_, resp):
                evs = [e for e in events(resp) if isinstance(e, dict)]
                assert evs and evs[-1]["type"] == "response.completed", evs[-3:]
            skill_reqs = peer.requests[start_req:]
            assert any(
                "WT_MARKER" in str(m.get("content", "")) for q in skill_reqs for m in q.get("messages", [])
            ), skill_reqs
            assert any(
                str(wt) in str(m.get("content", ""))
                for q in skill_reqs
                for m in q.get("messages", [])
                if m.get("role") == "tool"
            ), skill_reqs

            # 4. After server restart: still runs in worktree (file tools, shell, skills, @ search).
            stop_proc(proc, log)
            proc, log, server = start()
            _, _, outs, _ = run_turn(
                [
                    ("read_file", {"path": "wt_only.txt"}),
                    ("write_file", {"path": "after_restart.txt", "content": "r2\n"}),
                    ("shell", {"command": "pwd", "description": "pwd"}),
                ],
                sid=sid,
            )
            assert "from-worktree" in outs[0], outs
            assert (wt / "after_restart.txt").read_text() == "r2\n"
            assert not (ws / "after_restart.txt").exists()
            assert str(wt) in outs[2], outs
            assert "wt-skill" in session_skill_names(sid)
            assert "wt_only.txt" in mention_paths(sid, "wt_only")

            # 5. Switch back to root -> turns, skills, and @ search return to root.
            st, sw_back = api(server.url, fx.token, "POST", "/v1/worktrees/switch", {"dir": ""}, sid)
            assert st == 200 and sw_back["worktree_dir"] == "", (st, sw_back)
            _, _, outs, _ = run_turn(
                [
                    ("read_file", {"path": "root_only.txt"}),
                    ("write_file", {"path": "back_root.txt", "content": "b1\n"}),
                    ("shell", {"command": "pwd", "description": "pwd"}),
                ],
                sid=sid,
            )
            assert "from-root" in outs[0], outs
            assert (ws / "back_root.txt").read_text() == "b1\n"
            assert not (wt / "back_root.txt").exists()
            assert str(ws) in outs[2], outs
            run_turn(
                [("write_file", {"path": str(wt / "escape_after_back.txt"), "content": "nope\n"})],
                sid=sid,
                allow_fail=True,
            )
            assert not (wt / "escape_after_back.txt").exists()
            skills_back = session_skill_names(sid)
            assert "root-skill" in skills_back and "wt-skill" not in skills_back, skills_back
            assert "root_only.txt" in mention_paths(sid, "root_only")
            assert "wt_only.txt" not in mention_paths(sid, "wt_only")

            # 6. Fail-closed DB lookup in session_has_active_run: broken serve_response_lifecycle -> 500, DB unchanged!
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("ALTER TABLE serve_response_lifecycle RENAME COLUMN lease_expires_at TO broken_lease")
                conn.commit()
            finally:
                conn.close()
            try:
                st, err_body = api(server.url, fx.token, "POST", "/v1/worktrees/switch", {"dir": str(wt)}, sid)
                assert st == 500, (st, err_body)
                assert session_binding(db_path, sid) == (str(ws), "")
            finally:
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute("ALTER TABLE serve_response_lifecycle RENAME COLUMN broken_lease TO lease_expires_at")
                    conn.commit()
                finally:
                    conn.close()

            # 7. Deleted worktree since switch: switch to wt, delete wt with force=1, next turn falls back to root.
            st, sw2 = api(server.url, fx.token, "POST", "/v1/worktrees/switch", {"dir": str(wt)}, sid)
            assert st == 200, (st, sw2)
            st, deleted = api(
                server.url,
                fx.token,
                "DELETE",
                f"/v1/worktrees?dir={urllib.parse.quote(str(wt), safe='')}&force=1",
            )
            assert st == 200 and not wt.exists(), (st, deleted)
            # Before turn: session skills still gracefully falls back to root.
            assert "root-skill" in session_skill_names(sid)
            # Turn runs in root and clears the vanished worktree binding in SQLite.
            _, _, outs, _ = run_turn(
                [
                    ("read_file", {"path": "root_only.txt"}),
                    ("write_file", {"path": "after_delete.txt", "content": "d1\n"}),
                    ("shell", {"command": "pwd", "description": "pwd"}),
                ],
                sid=sid,
            )
            assert "from-root" in outs[0], outs
            assert (ws / "after_delete.txt").read_text() == "d1\n"
            assert str(ws) in outs[2], outs
            assert session_binding(db_path, sid) == (str(ws), "")
            assert "root_only.txt" in mention_paths(sid, "root_only")

            # 8. Any other saved folder stays refused with 409 (outside dir and unmanaged worktree).
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    "UPDATE sessions SET cwd = ?, worktree_dir = '' WHERE id = ?",
                    (str(outside_dir.resolve()), sid),
                )
                conn.commit()
            finally:
                conn.close()
            cid = "p-" + secrets.token_hex(4)
            st, err_body = api(
                server.url,
                fx.token,
                "POST",
                "/v1/responses",
                {
                    "stream": True,
                    "include_server_tools": True,
                    "agent": "developer",
                    "client_message_id": cid,
                    "input": [{"type": "message", "role": "user", "content": "hi", "client_message_id": cid}],
                },
                sid,
            )
            assert st == 409, (st, err_body)
            st, err_skill = api(
                server.url, fx.token, "POST", f"/v1/sessions/{sid}/skills/invoke", {"name": "root-skill"}, sid
            )
            assert st == 409, (st, err_skill)

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    "UPDATE sessions SET cwd = ?, worktree_dir = ? WHERE id = ?",
                    (str(unmanaged_wt.resolve()), str(unmanaged_wt.resolve()), sid),
                )
                conn.commit()
            finally:
                conn.close()
            cid = "p-" + secrets.token_hex(4)
            st, err_body = api(
                server.url,
                fx.token,
                "POST",
                "/v1/responses",
                {
                    "stream": True,
                    "include_server_tools": True,
                    "agent": "developer",
                    "client_message_id": cid,
                    "input": [{"type": "message", "role": "user", "content": "hi", "client_message_id": cid}],
                },
                sid,
            )
            assert st == 409, (st, err_body)
        finally:
            stop_proc(proc, log)


if __name__ == "__main__":
    main()
