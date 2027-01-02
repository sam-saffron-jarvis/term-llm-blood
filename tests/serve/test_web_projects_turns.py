#!/usr/bin/env python3
"""Turns honoring projects: project_id, no_project, unknown/archived/missing project, reload, restart, isolation across projects, skills, and @ search."""

import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import urllib.error
import urllib.request

from test_web_agent_controls import events, request
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from web_agent_fixture import Fixture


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


def main():
    binary = str(Path(sys.argv[1]).resolve())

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
        startup = Path(fx.workspace).resolve()
        (startup / "startup_secret.txt").write_text("STARTUP_SECRET\n")
        write_skill(startup, "startup-skill", "STARTUP_MARKER")

        proj_b = (fx.root / "projB").resolve()
        proj_b.mkdir()
        (proj_b / "b_only.txt").write_text("from-proj-B\n")
        write_skill(proj_b, "b-skill", "B_MARKER")

        proj_c = (fx.root / "projC").resolve()
        proj_c.mkdir()
        (proj_c / "c_only.txt").write_text("from-proj-C\n")
        write_skill(proj_c, "c-skill", "C_MARKER")

        def start(extra=None):
            args = ["--default-agent", "developer", "--yolo", *(extra or ["--projects"])]
            return launch_unpinned(fx, binary, args, auth=True)

        proc, log, server = start()

        def run_turn(
            tool_steps: list[tuple[str, dict]],
            *,
            sid: str = "",
            project_id: str = "",
            no_project: bool = False,
            allow_fail: bool = False,
        ):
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
                "input": [{"type": "message", "role": "user", "content": "go", "client_message_id": cid}],
            }
            if project_id:
                body["project_id"] = project_id
            if no_project:
                body["no_project"] = True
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
            return got_sid, reqs, tool_outputs

        def post_response_raw(*, sid: str = "", project_id: str = "", no_project: bool = False):
            cid = "p-" + secrets.token_hex(4)
            body = {
                "stream": True,
                "include_server_tools": True,
                "agent": "developer",
                "client_message_id": cid,
                "input": [{"type": "message", "role": "user", "content": "go", "client_message_id": cid}],
            }
            if project_id:
                body["project_id"] = project_id
            if no_project:
                body["no_project"] = True
            return api(server.url, fx.token, "POST", "/v1/responses", body, sid)

        def session_skill_names(sid: str) -> set[str]:
            st, data = api(server.url, fx.token, "GET", f"/v1/sessions/{sid}/skills", None, sid)
            assert st == 200, (st, data)
            return {s["name"] for s in data.get("skills", [])}

        def draft_skill_names(query: str) -> set[str]:
            st, data = api(server.url, fx.token, "GET", f"/v1/skills?{query}")
            assert st == 200, (st, data)
            return {s["name"] for s in data.get("skills", [])}

        def mention_paths(query: str, *, sid: str = "", project_id: str = "", no_project: bool = False) -> list[str]:
            text = f"@{query}"
            payload = {"text": text, "cursor_utf16": len(text), "limit": 10}
            if project_id:
                payload["project_id"] = project_id
            if no_project:
                payload["no_project"] = True
            st, data = api(server.url, fx.token, "POST", "/v1/mentions/search", payload, sid)
            assert st == 200, (st, data)
            return [item["path"] for item in data.get("items", [])]

        try:
            # 1. Capabilities advertises projects.enabled=true.
            st, caps = api(server.url, fx.token, "GET", "/v1/capabilities")
            assert st == 200 and caps["projects"]["enabled"] is True, (st, caps)

            # Register projects B and C.
            st, pb = api(server.url, fx.token, "POST", "/v1/projects", {"path": str(proj_b), "name": "B"})
            assert st == 201, (st, pb)
            pid_b = pb["project"]["id"]
            st, pc = api(server.url, fx.token, "POST", "/v1/projects", {"path": str(proj_c), "name": "C"})
            assert st == 201, (st, pc)
            pid_c = pc["project"]["id"]

            # 2. Unknown project -> 404 project_not_found; missing project -> 400 project_required;
            #    both project_id and no_project -> 400 invalid_project_selection.
            st, err = post_response_raw(project_id="prj_nope")
            assert st == 404 and err["error"]["code"] == "project_not_found", (st, err)
            st, err = post_response_raw()
            assert st == 400 and err["error"]["code"] == "project_required", (st, err)
            st, err = post_response_raw(project_id=pid_b, no_project=True)
            assert st == 400 and err["error"]["code"] == "invalid_project_selection", (st, err)

            # Draft skills & @ search for project B.
            assert "b-skill" in draft_skill_names(f"project_id={pid_b}")
            assert "startup-skill" not in draft_skill_names(f"project_id={pid_b}")
            assert "b_only.txt" in mention_paths("b_only", project_id=pid_b)
            assert "startup_secret.txt" not in mention_paths("startup_secret", project_id=pid_b)

            # 3. Chat in project B: file tools, shell, skills, @ search, and isolation from startup & C.
            sid_b, reqs_b, outs_b = run_turn(
                [
                    ("read_file", {"path": "b_only.txt"}),
                    ("write_file", {"path": "made_b.txt", "content": "b1\n"}),
                    ("edit_file", {"path": "made_b.txt", "old_text": "b1", "new_text": "b2"}),
                    ("glob", {"pattern": "*.txt"}),
                    ("grep", {"pattern": "from-proj-B"}),
                    ("shell", {"command": "pwd", "description": "pwd-b"}),
                ],
                project_id=pid_b,
            )
            assert "from-proj-B" in outs_b[0], outs_b
            assert (proj_b / "made_b.txt").read_text() == "b2\n"
            assert not (startup / "made_b.txt").exists()
            assert not (proj_c / "made_b.txt").exists()
            assert "b_only.txt" in outs_b[3], outs_b
            assert "from-proj-B" in outs_b[4], outs_b
            assert str(proj_b) in outs_b[5], outs_b
            sys_b = [m.get("content", "") for m in reqs_b[0].get("messages", []) if m.get("role") == "system"]
            assert any("b-skill" in s for s in sys_b) and not any("startup-skill" in s for s in sys_b), sys_b

            # Isolation: chat B cannot read or write startup folder or project C.
            run_turn(
                [("write_file", {"path": str(startup / "escape_from_b.txt"), "content": "nope\n"})],
                sid=sid_b,
                allow_fail=True,
            )
            assert not (startup / "escape_from_b.txt").exists()
            _, _, r_outs = run_turn(
                [("read_file", {"path": str(startup / "startup_secret.txt")})],
                sid=sid_b,
                allow_fail=True,
            )
            assert not any("STARTUP_SECRET" in o for o in r_outs), r_outs
            run_turn(
                [("write_file", {"path": str(proj_c / "escape_b_to_c.txt"), "content": "nope\n"})],
                sid=sid_b,
                allow_fail=True,
            )
            assert not (proj_c / "escape_b_to_c.txt").exists()

            # Skills & @ search bound to sid_b (without repeating project_id).
            skills_b = session_skill_names(sid_b)
            assert "b-skill" in skills_b and "startup-skill" not in skills_b and "c-skill" not in skills_b, skills_b
            assert "b_only.txt" in mention_paths("b_only", sid=sid_b)
            assert "startup_secret.txt" not in mention_paths("startup_secret", sid=sid_b)
            assert "c_only.txt" not in mention_paths("c_only", sid=sid_b)

            # Skill invoke in project B runs in project B with B_MARKER.
            plans.clear()
            plans.append([("shell", {"command": "pwd", "description": "pwd-skill-b"})])
            plan_step["idx"] = 0
            start_req = len(peer.requests)
            st, inv = api(
                server.url,
                fx.token,
                "POST",
                f"/v1/sessions/{sid_b}/skills/invoke",
                {"name": "b-skill", "arguments": "run"},
                sid_b,
            )
            assert st == 202, (st, inv)
            with request(server, "GET", inv["events_url"], token=fx.token, sid=sid_b) as (_, resp):
                evs = [e for e in events(resp) if isinstance(e, dict)]
                assert evs and evs[-1]["type"] == "response.completed", evs[-3:]
            skill_reqs = peer.requests[start_req:]
            assert any("B_MARKER" in str(m.get("content", "")) for q in skill_reqs for m in q.get("messages", []))
            assert any(
                str(proj_b) in str(m.get("content", ""))
                for q in skill_reqs
                for m in q.get("messages", [])
                if m.get("role") == "tool"
            )

            # 4. Reload metadata & second turn (omitting project_id) & cross-project conflict.
            st, reload_sess = api(server.url, fx.token, "GET", f"/v1/sessions/{sid_b}", None, sid_b)
            assert st == 200 and reload_sess.get("project_id") == pid_b, (st, reload_sess)
            st, selected_reload = api(server.url, fx.token, "GET", "/v1/sessions", None, sid_b)
            assert st == 200 and selected_reload["selected_session"].get("project_id") == pid_b, (st, selected_reload)

            _, _, outs_b2 = run_turn(
                [
                    ("write_file", {"path": "turn2_b.txt", "content": "t2\n"}),
                    ("shell", {"command": "pwd", "description": "pwd-b2"}),
                ],
                sid=sid_b,
            )
            assert (proj_b / "turn2_b.txt").read_text() == "t2\n"
            assert not (startup / "turn2_b.txt").exists()
            assert str(proj_b) in outs_b2[1], outs_b2

            st, conflict = post_response_raw(sid=sid_b, project_id=pid_c)
            assert st == 409 and conflict["error"]["code"] == "workspace_conflict", (st, conflict)

            # 5. Second chat in project C: two chats in two projects do not mix!
            sid_c, _, outs_c = run_turn(
                [
                    ("read_file", {"path": "c_only.txt"}),
                    ("write_file", {"path": "made_c.txt", "content": "c1\n"}),
                    ("shell", {"command": "pwd", "description": "pwd-c"}),
                ],
                project_id=pid_c,
            )
            assert sid_c != sid_b
            assert "from-proj-C" in outs_c[0], outs_c
            assert (proj_c / "made_c.txt").read_text() == "c1\n"
            assert not (proj_b / "made_c.txt").exists()
            assert not (startup / "made_c.txt").exists()
            assert str(proj_c) in outs_c[2], outs_c
            skills_c = session_skill_names(sid_c)
            assert "c-skill" in skills_c and "b-skill" not in skills_c, skills_c
            assert "c_only.txt" in mention_paths("c_only", sid=sid_c)
            assert "b_only.txt" not in mention_paths("b_only", sid=sid_c)

            # Alternate back to sid_b to prove zero cross-talk.
            _, _, outs_b3 = run_turn([("read_file", {"path": "b_only.txt"})], sid=sid_b)
            assert "from-proj-B" in outs_b3[0], outs_b3

            # 6. Server restart: both sid_b and sid_c stay bound to their projects.
            stop_proc(proc, log)
            proc, log, server = start()
            _, _, outs_br = run_turn(
                [
                    ("write_file", {"path": "restart_b.txt", "content": "rb\n"}),
                    ("shell", {"command": "pwd", "description": "pwd-br"}),
                ],
                sid=sid_b,
            )
            assert (proj_b / "restart_b.txt").read_text() == "rb\n"
            assert str(proj_b) in outs_br[1], outs_br
            assert "b-skill" in session_skill_names(sid_b)
            assert "b_only.txt" in mention_paths("b_only", sid=sid_b)

            _, _, outs_cr = run_turn(
                [
                    ("write_file", {"path": "restart_c.txt", "content": "rc\n"}),
                    ("shell", {"command": "pwd", "description": "pwd-cr"}),
                ],
                sid=sid_c,
            )
            assert (proj_c / "restart_c.txt").read_text() == "rc\n"
            assert str(proj_c) in outs_cr[1], outs_cr

            # 7. Archived project: fresh chat refused with 409 project_archived; existing chat continues!
            st, arch = api(server.url, fx.token, "PATCH", f"/v1/projects/{pid_b}", {"archived": True})
            assert st == 200, (st, arch)
            st, err = post_response_raw(project_id=pid_b)
            assert st == 409 and err["error"]["code"] == "project_archived", (st, err)
            _, _, outs_ba = run_turn(
                [
                    ("write_file", {"path": "archived_cont.txt", "content": "ok\n"}),
                    ("shell", {"command": "pwd", "description": "pwd-ba"}),
                ],
                sid=sid_b,
            )
            assert (proj_b / "archived_cont.txt").read_text() == "ok\n"
            assert str(proj_b) in outs_ba[1], outs_ba

            # 8. Project whose folder is gone: both fresh and existing chats, skills, and @ search -> 409 project_unavailable.
            shutil.rmtree(proj_c)
            st, err = post_response_raw(project_id=pid_c)
            assert st == 409 and err["error"]["code"] == "project_unavailable", (st, err)
            st, err = post_response_raw(sid=sid_c)
            assert st == 409 and err["error"]["code"] == "project_unavailable", (st, err)
            st, err = api(server.url, fx.token, "GET", f"/v1/sessions/{sid_c}/skills", None, sid_c)
            assert st == 409 and err["error"]["code"] == "project_unavailable", (st, err)
            st, err = api(
                server.url,
                fx.token,
                "POST",
                "/v1/mentions/search",
                {"text": "@c_only", "cursor_utf16": 7, "limit": 10},
                sid_c,
            )
            assert st == 409 and err["error"]["code"] == "project_unavailable", (st, err)

            # 9. Explicit no_project=true still works when --projects is enabled (runs in startup dir).
            sid_np, _, outs_np = run_turn(
                [
                    ("read_file", {"path": "startup_secret.txt"}),
                    ("shell", {"command": "pwd", "description": "pwd-np"}),
                ],
                no_project=True,
            )
            assert "STARTUP_SECRET" in outs_np[0] and str(startup) in outs_np[1], outs_np
            assert sid_np not in (sid_b, sid_c)

            # 10. Failure to persist the project binding must report response.failed (not silently succeed).
            st, unarch = api(server.url, fx.token, "PATCH", f"/v1/projects/{pid_b}", {"archived": False})
            assert st == 200, (st, unarch)
            db_path = fx.root / "sessions.db"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """CREATE TRIGGER fail_project_bind BEFORE UPDATE OF project_id ON sessions
                       WHEN NEW.project_id != ''
                       BEGIN SELECT RAISE(ABORT, 'bind failed'); END"""
                )
                conn.commit()
            finally:
                conn.close()
            try:
                plans.clear()
                plans.append([])
                plan_step["idx"] = 0
                cid = "p-" + secrets.token_hex(4)
                body = {
                    "stream": True,
                    "include_server_tools": True,
                    "agent": "developer",
                    "project_id": pid_b,
                    "client_message_id": cid,
                    "input": [{"type": "message", "role": "user", "content": "fail-bind", "client_message_id": cid}],
                }
                with request(server, "POST", "/v1/responses", token=fx.token, payload=body) as (_, resp):
                    evs = [e for e in events(resp) if isinstance(e, dict)]
                    assert evs and evs[-1]["type"] == "response.failed", evs[-3:]
            finally:
                conn = sqlite3.connect(str(db_path))
                try:
                    conn.execute("DROP TRIGGER IF EXISTS fail_project_bind")
                    conn.commit()
                finally:
                    conn.close()
        finally:
            stop_proc(proc, log)


if __name__ == "__main__":
    main()
