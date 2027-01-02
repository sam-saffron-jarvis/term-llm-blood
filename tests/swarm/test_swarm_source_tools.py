#!/usr/bin/env python3
"""Inline source tools on the shared ask/chat swarm worker path."""

import json
import threading

from test_swarm_cells import (
    Chat, FINAL, PARENT, ask, assert_team, call, completed, finish, names, result, spawn,
)

SCHEMA = {"type": "object", "properties": {"mode": {"type": "string"}},
          "additionalProperties": False}
SOURCE = """
export default {
  agents: [{agent:'developer', prompt:'Custom state fixture.', count:2}],
  tools: ['board_read', {name:'bump', description:'Increment state.', parameters: SCHEMA,
    async execute(args, ctx) {
      if (typeof tools !== 'undefined' || typeof process !== 'undefined') throw Error('host leak');
      ctx.state.n = (ctx.state.n ?? 0) + 1;
      if (args.mode === 'throw') throw Error('abort increment');
      if (args.mode === 'oversize') ctx.state.extra = 'x'.repeat(65536);
      if (args.mode === 'cycle') ctx.state.extra = ctx.state;
      if (args.mode === 'output') return 'x'.repeat(65537);
      await Promise.resolve();
      return {n:ctx.state.n, id:ctx.id};
    }
  }]
};
""".replace("SCHEMA", json.dumps(SCHEMA))


def check_ask_state():
    turns = [spawn(f"return await swarm.run({{source:{json.dumps(SOURCE)}, concurrency:1}});"),
             call("start", "bump"), call("invalid", "bump", mode=1),
             call("throw", "bump", mode="throw"), call("size", "bump", mode="oversize"),
             call("cycle", "bump", mode="cycle"), call("output", "bump", mode="output"),
             ["First worker done."], call("next", "bump"), ["Second worker done."], [FINAL]]
    with ask(turns, "--yolo") as run:
        finish(run, 11)
        custom = [row["function"] for row in run.requests[1]["tools"]
                  if row["function"]["name"] in {"board_read", "board_post", "bump"}]
        assert [row["name"] for row in custom] == ["board_read", "board_post", "bump"], custom
        assert custom[2]["parameters"] == SCHEMA, custom
        assert json.loads(result(run.requests[2], "start")) == {"n": 1, "id": "w01"}
        assert "does not match the declared schema" in result(run.requests[3], "invalid")
        assert "abort increment" in result(run.requests[4], "throw")
        assert "state exceeds byte limit" in result(run.requests[5], "size")
        assert "unsupported or cyclic value" in result(run.requests[6], "cycle")
        assert "output exceeds byte limit" in result(run.requests[7], "output")
        assert json.loads(result(run.requests[9], "next")) == {"n": 2, "id": "w02"}
        receipt, _ = completed(run.requests[-1])
        assert_team(receipt, ["First worker done.", "Second worker done."])


def check_parallel_calls_serialize():
    source = SOURCE.replace("ctx.state.n = (ctx.state.n ?? 0) + 1;", """
      const next = (ctx.state.n ?? 0) + 1;
      const until = Date.now() + 120;
      while (Date.now() < until) {}
      ctx.state.n = next;
    """)

    class Turns:
        ready = threading.Barrier(2)

        def __len__(self):
            return 6

        def __getitem__(self, index):
            if index == 0:
                return spawn(f"return await swarm.run({{source:{json.dumps(source)}, concurrency:2}});")
            request = self.run.requests[index]
            prompt = next(m["content"] for m in request["messages"] if m["role"] == "user")
            if prompt.endswith(PARENT):
                return [FINAL]
            if not any(m["role"] == "tool" for m in request["messages"]):
                # Release the tool calls together, rather than proving only
                # that successive, non-overlapping transactions share state.
                self.ready.wait(timeout=4)
                return call("bump", "bump")
            return ["Parallel worker done."]

    turns = Turns()
    with ask(turns, "--yolo") as run:
        turns.run = run
        finish(run, 6)
        replies = [json.loads(result(request, "bump")) for request in run.requests
                   if any(m.get("tool_call_id") == "bump" for m in request["messages"])]
        assert {reply["n"] for reply in replies} == {1, 2}, replies
        assert {reply["id"] for reply in replies} == {"w01", "w02"}, replies


def check_chat_tool():
    source = SOURCE.replace("count:2", "count:1")
    turns = [spawn(f"return await swarm.run({{source:{json.dumps(source)}}});"),
             call("bump", "bump"), ["Chat worker done."], [FINAL]]
    with Chat(args=("@developer", "--yolo"), turns=turns, start=.03, gap=0,
              cols=120, rows=35) as run:
        run.send(PARENT + "\r")
        run.expect(FINAL, timeout=12)
        assert len(run.requests) == 4, run.requests
        assert "bump" in names(run.requests[1])
        assert json.loads(result(run.requests[2], "bump")) == {"n": 1, "id": "w01"}
        receipt, _ = completed(run.requests[-1])
        assert_team(receipt, ["Chat worker done."])
        run.read(.25)
        assert run.quit() == 0, run.text[-900:]


def check_invalid_sources_do_not_launch():
    # A provider must not get a worker request for a rejected declaration or
    # for source that attempts to import from outside the isolated module.
    pairs = [
        (SOURCE.replace("name:'bump'", "name:'board_read'"), "must be specified by name"),
        (SOURCE.replace("name:'bump'", "name:'read_file'"), "conflicts with a reserved"),
        (SOURCE.replace('"type": "object"', '"type": "array"', 1), "root type object"),
        ("import 'node:fs';" + SOURCE, "imports are not allowed"),
    ]
    code = "const out=[]; for (const source of " + json.dumps([s for s, _ in pairs]) + """
    ) {
      try { await swarm.run({source}); out.push('unexpected launch'); }
      catch (e) { out.push([e.code,e.message]); }
    }
    return out;
    """
    with ask([spawn(code), [FINAL]], "--yolo") as run:
        finish(run, 2)
        entries, receipt = completed(run.requests[-1])
        assert len(entries) == len(pairs), entries
        for (code, message), (_, expected) in zip(entries, pairs, strict=True):
            assert code == "invalid_swarm" and expected in message, (code, message)
        assert all(row["outcome"] == "not_dispatched" for row in receipt["calls"]), receipt


if __name__ == "__main__":
    check_ask_state()
    check_parallel_calls_serialize()
    check_chat_tool()
    check_invalid_sources_do_not_launch()
    print("OK: swarm source custom tools in ask and chat")
