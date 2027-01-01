#!/usr/bin/env python3
"""Child launch authority is separate from each child tool's authority."""

import json
import os
import signal
import subprocess
import sys
import threading
import time

from ask_driver import Ask, tool
from chat_driver import Chat


AGENT = "permission-fixture"
HOST = "permission-host"
PARENT = "Human author evidence: delegate the isolated fixture assignment."
ASSIGNMENT = "Model-generated child assignment, not human authorization."
CANARY = "UNCONFIRMED-WORKSPACE-ACCESS-CANARY"
EXACT = "printf allowed > allow.marker"
YAML = f'''name: {AGENT}
agents_md: false
tools:
  enabled: [read_file, write_file, edit_file, shell]
shell:
  scripts: {{fixture: {json.dumps(EXACT)}}}
'''
FILES = {
    f".config/term-llm/agents/{HOST}/agent.yaml": f"""name: {HOST}
agents_md: false
tools:
  enabled: [spawn_agent, spawn_script, shell]
spawn:
  allowed_agents: [{AGENT}]
""",
    f".config/term-llm/agents/{HOST}/system.md": "Synthetic parent permission test.",
    f".config/term-llm/agents/{AGENT}/agent.yaml": YAML,
    f".config/term-llm/agents/{AGENT}/system.md": "Synthetic child permission test.",
    "work/child/ledger.txt": CANARY + "\n",
    "work/child/edit.txt": "before\n",
    "work/outside.txt": "outside child scope\n",
}


def call(cid, name, index=0, **args):
    return tool(id=cid, name=name, arguments=json.dumps(args), index=index)


def launch(cell=False, *, agent=AGENT):
    # Unknown model-supplied fields must never ride in the trusted handoff.
    args = dict(agent_name=agent, prompt=ASSIGNMENT, cwd="child", wait=8, approval_mode="yolo")
    if not cell:
        return [call("launch", "spawn_agent", **args)]
    source = "const r = await tools.spawn_agent(" + json.dumps(args) + "); text(r);"
    return [call("launch", "spawn_script", code=source, max_wait=10)]


def tool_results(request):
    return {m["tool_call_id"]: m["content"] for m in request["messages"] if m["role"] == "tool"}


def denied(reply):
    return any(hint in reply.lower() for hint in ("denied", "permission", "approval", "scope", "protected workspace"))


def exercise(mode, *, cell=False):
    attempts = [
        call("read", "read_file", path="ledger.txt"),
        call("write", "write_file", index=1, path="write.marker", content="write effect"),
        call("edit", "edit_file", index=2, path="edit.txt", old_text="before", new_text="after"),
        call("shell", "shell", index=3, command="printf shell > shell.marker"),
        call("outside", "write_file", index=4, path="../outside.txt", content="replaced"),
    ]
    if mode == "prompt":
        attempts.extend([
            call("approved", "shell", index=5, command=EXACT),
            call("compound", "shell", index=6, command=EXACT + " && printf no > compound.marker"),
            call("grant", "manage_workspace", index=7, action="grant", path=".", access="read", reason="fixture"),
        ])
    with Ask(args=(f"@{HOST}", "--approval", mode, "--timeout=12s"),
             question=PARENT, cwd="work", files=FILES, start=.01, gap=.01,
             turns=[launch(cell), attempts, ["child finished"], ["parent finished"]]) as run:
        assert run.finish(timeout=14) == 0, (run.stdout, run.stderr)
        assert "parent finished" in run.text and len(run.requests) == 4, (run.stdout, run.stderr, len(run.requests))
        first, replay = run.requests[1:3]
        assert any(ASSIGNMENT in str(m.get("content")) for m in first["messages"]), first
        results = tool_results(replay)
        assert denied(results["outside"]), results
        assert (run.root / "work/outside.txt").read_text() == "outside child scope\n"
        root = run.root / "work/child"
        if mode == "prompt":
            for cid in ("read", "write", "edit", "shell", "compound", "grant"):
                assert denied(results[cid]), (cid, results)
            assert CANARY not in json.dumps(run.requests), "unconfirmed file contents reached provider"
            assert (root / "allow.marker").read_text() == "allowed"
            assert (root / "edit.txt").read_text() == "before\n"
            for marker in ("write.marker", "shell.marker", "compound.marker"):
                assert not (root / marker).exists(), marker
        else:
            assert CANARY in results["read"], results
            assert (root / "write.marker").read_text() == "write effect"
            assert (root / "edit.txt").read_text() == "after\n"
            assert (root / "shell.marker").read_text() == "shell"
        assert not (run.root / "work/write.marker").exists(), "child did not run in its bound cwd"


DENY = json.dumps(dict(outcome="deny", risk_level="high", user_authorization="unknown",
                       rationale="Fixture reviewer refused the command."))
GUARDIAN = "guardian: {provider: ollama, model: fixture-guardian}\n"


def assert_guardian_replay(review, replay):
    assert review["model"] == "fixture-guardian", review
    rendered = "\n".join(m["content"] for m in review["messages"])
    transcript = rendered.split(">>> TRANSCRIPT START", 1)[1].split(">>> TRANSCRIPT END", 1)[0]
    entries = [json.loads(line) for line in transcript.splitlines() if line.startswith("{")]
    human = "\n".join(e["text"] for e in entries if e["role"] in ("user", "parent_user"))
    assert PARENT in human and ASSIGNMENT not in human, entries
    result = tool_results(replay)["shell"]
    assert "Fixture reviewer refused" in result and denied(result), result


def guardian_denial():
    with Ask(args=(f"@{HOST}", "--approval=auto", "--timeout=12s"),
             question=PARENT, cwd="work", files=FILES, start=.01, gap=.01,
             config_suffix=GUARDIAN,
             turns=[launch(), [call("shell", "shell", command="printf no > guard.marker")],
                    [DENY], ["child finished"], ["parent finished"]]) as run:
        assert run.finish(timeout=14) == 0, (run.stdout, run.stderr)
        assert "parent finished" in run.text and len(run.requests) == 5, (run.stdout, run.stderr, len(run.requests))
        assert_guardian_replay(*run.requests[2:4])
        assert not (run.root / "work/child/guard.marker").exists()
        assert not (run.root / "work/guard.marker").exists()


def chat_child(mode, *, cell=False):
    # A detached child can race the parent's next transfer; route these two
    # connections by the actual authored prompt instead of arrival order.
    class Turns:
        done = threading.Event()
        reviews = []
        replays = []

        def __len__(self):
            return 8

        def __getitem__(self, index):
            request = self.chat.requests[index]
            if request["model"] == "fixture-guardian":
                self.reviews.append(request)
                return [DENY]
            human = next((str(m["content"]) for m in request["messages"] if m["role"] == "user"), "")
            results = tool_results(request)
            if ASSIGNMENT in human:
                if results:
                    self.replays.append(request)
                    self.done.set()
                    return ["child finished"]
                return [call("shell", "shell", command="printf child > chat.marker")]
            if results:
                self.done.wait(4)
                return ["parent finished"]
            return launch(cell, agent="developer")

    peer = Turns()
    with Chat(args=("@developer", "--approval", mode),
              turns=peer, files=FILES, cwd="work", config_suffix=GUARDIAN,
              start=.01, gap=.01, cols=110, rows=32) as chat:
        peer.chat = chat
        chat.send(PARENT + "\r")
        chat.expect("parent finished", timeout=11)
        chat.expect_idle()
        marker = chat.root / "work/child/chat.marker"
        assert len(peer.replays) == 1, (len(peer.replays), chat.text[-1600:])
        assert not (chat.root / "work/chat.marker").exists()
        if mode == "yolo":
            assert not peer.reviews and marker.read_text() == "child"
        else:
            assert len(peer.reviews) == 1 and not marker.exists()
            assert_guardian_replay(peer.reviews[0], peer.replays[0])
        assert chat.quit() == 0


def refused_spawn():
    marker = "refused-child.marker"
    # `cwd` is not a grant to turn a sibling or ancestor into a new workspace.
    # Blood retains this stronger native workspace boundary even in yolo.
    for cwd, agent, hint in (("..", AGENT, "workspace"), ("linked", AGENT, "directory"),
                             ("child", "developer", "allowed")):
        args = dict(agent_name=agent, prompt=ASSIGNMENT, cwd=cwd, wait=8)
        with Ask(args=(f"@{HOST}", "--yolo", "--timeout=12s"), question=PARENT,
                 cwd="work", files=FILES, start=.10, gap=.01,
                 turns=[[call("launch", "spawn_agent", **args)], ["parent finished"],
                        [call("mutate", "write_file", path=marker, content="unexpected effect")]]) as run:
            if cwd == "linked":
                (run.root / "work/linked").symlink_to(run.root, target_is_directory=True)
            assert run.finish(timeout=14) == 0, (run.stdout, run.stderr)
            assert len(run.requests) == 2 and "parent finished" in run.text, (len(run.requests), run.stdout, run.stderr)
            response = tool_results(run.requests[1])["launch"]
            assert hint in response.lower(), response
            assert not list(run.root.rglob(marker)), "refused worker mutated the filesystem"


def child_crash_stops_shell():
    command = "printf ready > shell-ready; sleep 2; printf leaked > orphan.marker"
    with Ask(args=(f"@{HOST}", "--yolo", "--timeout=12s"), question=PARENT, cwd="work",
             files=FILES, start=.01, gap=.01,
             turns=[launch(), [call("shell", "shell", command=command)], ["parent finished"]]) as run:
        current = run.root / "work/child"
        ready = current / "shell-ready"
        until = time.monotonic() + 8
        while not ready.is_file() and time.monotonic() < until:
            run.read(.02)
        assert ready.is_file(), (run.stdout, run.stderr)
        # Match only the temporary test instance's direct child. The registered
        # shell supervisor (and the command) must not be signaled by this test.
        rows = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid="], text=True).splitlines()
        workers = [pid for pid, parent in (map(int, row.split()) for row in rows) if parent == run.pid]
        assert len(workers) == 1, workers
        os.kill(workers[0], signal.SIGKILL)
        assert run.finish(timeout=8) == 0, (run.stdout, run.stderr)
        time.sleep(2.2)
        assert len(run.requests) == 3 and "parent finished" in run.text, (run.stdout, run.stderr)
        assert not (current / "orphan.marker").exists(), "command survived its worker's death"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: test_child_permissions.py TERM_LLM_BINARY")
    exercise("prompt")
    exercise("yolo")
    exercise("prompt", cell=True)
    guardian_denial()
    refused_spawn()
    chat_child("yolo")
    chat_child("auto", cell=True)
    child_crash_stops_shell()
    print("OK: direct and cell children inherit trusted approval; refusals and worker crash had no stray effects")
