#!/usr/bin/env python3
"""A replacement web model gets the pinned tool inventory, not a grant to read."""
import json
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

from refusal_fixture import Lab, answer, call, policy
from test_web_agent_controls import events, finish, json_request, start, until_prompt

with Lab() as lab:
    lab.configure([policy()], "    on_refusal: backup\n", target=[call("local.txt"), answer("continued after denial")])
    home = lab.root / "home"
    workspace = lab.root / "workspace"
    workspace.mkdir()
    (workspace / "local.txt").write_text("PRIVATE denial fixture content")
    registry = home / "term-llm" / "agents" / "reader"
    registry.mkdir(parents=True)
    (registry / "agent.yaml").write_text("name: reader\ntools: {enabled: [read_file]}\n")
    (registry / "system.md").write_text("Installed web agent fixture instructions.\n")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    endpoint = SimpleNamespace(url=f"http://127.0.0.1:{port}/fixture")
    token = "private-web-fixture"
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home), "XDG_DATA_HOME": str(home), "PATH": "/usr/bin:/bin"}
    with subprocess.Popen([sys.argv[1], "--config", str(lab.config), "serve", "web", "--port", str(port),
                           "--base-path", "/fixture", "--token", token, "--agent", "reader", "--approval", "prompt", "--read-dir", str(workspace)],
                          cwd=workspace, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except ConnectionRefusedError:
                    assert proc.poll() is None, proc.stderr.read()
                    time.sleep(.025)
            with start(endpoint, "Read the fixture file", agent="reader", token=token) as (_, response):
                replies = events(response)
                prompt = until_prompt(replies)
                sid, rid = (response.getheader(name) for name in ("X-Session-ID", "X-Response-ID"))
                choices = {item["choice"]: item["index"] for item in prompt["options"]}
                assert lab.sides == ["source", "target"] and set(choices) == {"once", "deny"}
                assert {entry["name"] for entry in lab.requests[1][1]["tools"]} == {"read_file"}
                json_request(endpoint, "POST", f"/v1/sessions/{sid}/approval", sid=sid, token=token,
                             payload={"response_id": rid, "approval_id": prompt["approval_id"], "choice": choices["deny"],
                                      "resume_auto": False})
                done = finish(replies, "response.completed")
                assert done[-1]["response"]["model"] == "backup-model", done
            assert lab.sides == ["source", "target", "target"], lab.sides
            result, = [entry["output"] for entry in lab.requests[-1][1]["input"] if entry.get("type") == "function_call_output"]
            assert "denied" in result.lower() and "PRIVATE denial fixture content" not in json.dumps(lab.requests), result
        finally:
            proc.terminate()
            proc.wait(5)
print("OK: web agent handover preserves its real approval gate and target receives only the denial")
