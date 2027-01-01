#!/usr/bin/env python3
"""Loopback ask/chat journeys for Go's cell → swarm → child path."""

import json

from ask_driver import Ask, tool
from cell_fixture import cell_receipt
from chat_driver import Chat

PARENT = "Run a synthetic team in a code cell."
FINAL = "Synthetic team checks finished."
WORKER_TOOLS = {"spawn_agent", "wait_agent", "cancel_agent", "continue_agent", "list_agents"}
ONE_MEMBER = "{agents:[{agent:'developer',prompt:'Check the synthetic fixture.'}]}"


def call(call_id, name, **arguments):
    return [tool(call_id, name, json.dumps(arguments))]


def spawn(code, **arguments):
    return call("team", "spawn_script", code=code, label="test team", **arguments)


def names(request):
    return {entry["function"]["name"] for entry in request.get("tools", [])}


def result(request, call_id):
    matches = [m["content"] for m in request["messages"]
               if m["role"] == "tool" and m.get("tool_call_id") == call_id]
    assert len(matches) == 1, (call_id, matches)
    return matches[0]


def observation(request, call_id="team"):
    receipt = cell_receipt(result(request, call_id))
    assert receipt["tool_call_id"] in ("team", call_id), receipt
    return receipt["output"], receipt


def completed(request, call_id="team"):
    output, receipt = observation(request, call_id)
    assert receipt["status"] == "completed" and receipt["state_committed"], receipt
    return json.loads(output), receipt


def assert_team(run, outputs, posts=None):
    assert run["id"] and run["status"] == "completed", run
    assert run["counts"] == {"total": len(outputs), "completed": len(outputs)}, run
    assert run.get("board_posts") == posts, run
    for i, (member, output) in enumerate(zip(run["members"], outputs, strict=True), 1):
        assert member["id"] == f"w{i:02}" and member["agent_id"], member
        assert member["agent"] == "developer" and member["status"] == "completed", member
        assert member["output"] == output and not member.get("result_pending"), member


def ask(turns, *args):
    return Ask(args=("@developer", *args), turns=turns, question=PARENT, cwd="work",
               start=.02, gap=0)


def finish(ask_run, count):
    assert ask_run.finish(timeout=12) == 0, (ask_run.text, ask_run.stderr)
    assert FINAL in ask_run.text, ask_run.text
    assert len(ask_run.requests) == count, ask_run.requests


def check_board_handoff():
    args = """{agents:[{agent:'developer',prompt:'Publish a synthetic handoff.'},
                        {agent:'developer',prompt:'Read the synthetic handoff.'}], concurrency:1}"""
    turns = [spawn(f"return await swarm.run({args});"),
             call("post", "board_post", message="fixture handoff green"), ["Author finished."],
             call("read", "board_read"), ["Reader finished."], [FINAL]]
    with ask(turns, "--yolo") as run:
        finish(run, 6)
        for child in (run.requests[1], run.requests[3]):
            assert {"board_read", "board_post"} <= names(child), names(child)
            assert not names(child) & WORKER_TOOLS, names(child)
        board = json.loads(result(run.requests[4], "read"))
        assert any(p["from"] == "w01" and p["message"] == "fixture handoff green"
                   for p in board["posts"]), board
        receipt, _ = completed(run.requests[-1])
        assert "fixture handoff green" not in json.dumps(receipt), receipt
        assert_team(receipt, ["Author finished.", "Reader finished."], posts=1)


def check_chat_board_subset():
    team_args = ONE_MEMBER[:-1] + ",tools:['board_read']}"
    turns = [spawn(f"return await swarm.run({team_args});"),
             call("read", "board_read"), ["Chat child finished."], [FINAL]]
    with Chat(args=("@developer", "--yolo"), turns=turns, start=.03, gap=0,
              cols=120, rows=35) as run:
        run.send(PARENT + "\r")
        run.expect(FINAL, timeout=12)
        assert len(run.requests) == 4, run.requests
        assert "board_read" in names(run.requests[1]), names(run.requests[1])
        assert "board_post" not in names(run.requests[1]), names(run.requests[1])
        assert json.loads(result(run.requests[2], "read"))["posts"]
        receipt, _ = completed(run.requests[-1])
        assert_team(receipt, ["Chat child finished."])
        # The final answer is painted before terminal input is accepted.
        run.read(.25)
        assert run.quit() == 0, run.text[-900:]


def check_invalid_plan_and_recovery():
    # Named assignments are not part of the pinned Go plan schema. A bad
    # second assignment must prevent even the first from being dispatched.
    code = """
let reason;
try {
  await swarm.run({agents:[{agent:'developer',prompt:'Never start the leading member.'},
    {agent:'missing',prompt:'Never start this member either.'}]});
} catch (e) { reason = e.message; }
let error;
let validation;
try {
  await swarm.run({agents:[{agent:'developer',prompt:'Never start the leading member.'},
    {agent:'developer',name:'unsupported',prompt:'Never start this member either.'}]});
} catch (e) { error = e.code; validation = e.message; }
return {error, reason, validation, run: await swarm.run({agents:[{agent:'developer',prompt:'Valid member.'}],tools:[]})};
"""
    turns = [spawn(code), ["Only the valid assignment ran."], [FINAL]]
    with ask(turns, "--yolo") as run:
        finish(run, 3)
        assert not any(n.startswith("board_") for n in names(run.requests[1])), names(run.requests[1])
        output, receipt = completed(run.requests[-1])
        assert output["error"] == "invalid_swarm", output
        # Pinned Go tools/swarm_preflight.go and swarm/code_mode.go name
        # the failing member or assignment, including the underlying reason.
        assert "swarm preflight w02 (missing): agent 'missing' is not in the allowed list" in output["reason"], output
        assert 'swarm agents[1]: unknown field "name"' in output["validation"], output
        assert [row["outcome"] for row in receipt["calls"][:2]] == ["not_dispatched"] * 2, receipt
        assert_team(output["run"], ["Only the valid assignment ran."])


def check_headless_child_write_denial():
    marker = "denied-team-marker.txt"
    turns = [spawn(f"return await swarm.run({ONE_MEMBER});"),
             call("write", "write_file", path=marker, content="must never be written"),
             ["Child observed the refusal."], [FINAL]]
    with ask(turns, "--approval", "prompt") as run:
        finish(run, 4)
        assert "write_file" in names(run.requests[1]), names(run.requests[1])
        denied = result(run.requests[2], "write").lower()
        assert "denied" in denied and "approv" in denied, denied
        assert not (run.root / "work" / marker).exists(), marker
        receipt, _ = completed(run.requests[-1])
        assert_team(receipt, ["Child observed the refusal."], posts=0)


def check_yield_and_wait_without_replay():
    class Turns:
        def __len__(self):
            return 4

        def __getitem__(self, index):
            if index == 0:
                # The delayed call gives the foreground a chance to observe a
                # live cell, even on a machine that streams the next turn slowly.
                return spawn(f"await sleep(400); return await swarm.run({ONE_MEMBER});", max_wait=0)
            request = self.run.requests[index]
            prompt = next(m["content"] for m in request["messages"] if m["role"] == "user")
            if not prompt.endswith(PARENT):
                return ["Waited child finished."]
            seen = {m.get("tool_call_id") for m in request["messages"] if m["role"] == "tool"}
            if "observe" in seen:
                return [FINAL]
            _, receipt = observation(request)
            assert receipt["status"] in ("running", "yielded"), receipt
            return call("observe", "wait_script", cell_id=receipt["cell_id"], max_wait=8)

    turns = Turns()
    with ask(turns, "--yolo") as run:
        turns.run = run
        finish(run, 4)
        first, waiting = [request for request in run.requests[1:]
                          if any(m["role"] == "user" and m["content"].endswith(PARENT)
                                 for m in request["messages"])]
        _, live = observation(first)
        result_run, observed = completed(waiting, "observe")
        assert observed["cell_id"] == live["cell_id"], (live, observed)
        assert_team(result_run, ["Waited child finished."], posts=0)


if __name__ == "__main__":
    check_board_handoff()
    check_chat_board_subset()
    check_invalid_plan_and_recovery()
    check_headless_child_write_denial()
    check_yield_and_wait_without_replay()
    print("OK: five ask/chat cell, swarm, and child journeys")
