#!/usr/bin/env python3
"""Streaming ask bridge, profile ceiling, and wire bounds on synthetic input."""

import json
from pathlib import Path

from ask_driver import Ask, tool
from cell_fixture import cell_receipt


CODE = r'''
const names = Object.keys(tools);
const first = (await describeTools(names))[0];
first.inputSchema.properties.path.type = "mutated";
const detached = (await describeTools(["read_file"]))[0].inputSchema.properties.path.type;
let getterRan = false;
const cyclic = {};
cyclic.path = cyclic;
const malformed = [[], null, cyclic, {path: NaN}, {get path() { getterRan = true; }},
                   {path: "ignored", toJSON() { getterRan = true; }},
                   {path: "x".repeat(9000)}, {path: "a\u0000b"}];
const errors = [];
for (const args of malformed) {
  try { await tools.read_file(args); errors.push("not rejected"); }
  catch (error) { errors.push(error.message); }
}
let denied;
try { await tools.grep({pattern:"synthetic"}); }
catch (error) { denied = error.code; }
const missing = await tools.read_file({path:"absent.txt"});
const noPath = await tools.read_file({});
const big = await tools.read_file({path:"bulk.txt"});
const again = await tools.read_file({path:"small.txt"});
return {names, detached, denied, errors, getterRan,
        missing: [missing.isError, missing.timedOut], noPath: [noPath.isError, noPath.timedOut],
        clipped: !big.isError && !big.timedOut && big.text.endsWith(" [truncated]") &&
            !big.text.includes("\uFFFD") && encodeURIComponent(big.text).replace(/%../g,"x").length <= 8192,
        again: !again.isError && !again.timedOut && again.text.includes("fixture-small")};
'''


def check():
    # The checked-in C string is produced from the JavaScript, not a second prelude.
    src = Path(__file__).resolve().parents[2] / "src/internal/codemode"
    body = (src / "prelude.js").read_text(encoding="utf-8")
    overview = (src / "swarm_help.blood").read_text(encoding="utf-8").split('r##"', 1)[1].split('"##', 1)[0]
    factory = (src / "swarm_help.js").read_text(encoding="utf-8").strip()
    body = body.replace("/* generated swarm help */", "const swarmHelpOverview = "
                        + json.dumps(overview, ensure_ascii=False)
                        + ";\n  const swarmHelpFactory = " + factory + ";")
    assert (src / "prelude.h").read_text(encoding="utf-8") == (
        "// Generated from prelude.js by scripts/generate/codemode_prelude.py\nstatic const char cm_prelude[] = "
        + json.dumps(body, ensure_ascii=False) + ";\n"
    )
    files = {
        '.config/term-llm/agents/bridge-reviewer/agent.yaml':
            'name: Fixture Reviewer\nagents_md: false\ntools:\n  enabled: [spawn_script, read_file]\n',
        '.config/term-llm/agents/bridge-reviewer/system.md': 'Review the synthetic fixture.\n',
        'bulk.txt': ('"' * 599 + '𐐷é' * 30 + '\n') * 24,
        'small.txt': 'fixture-small\n',
    }
    # An explicit --tools list would replace, not exercise, Go's profile selection.
    with Ask(args=('--agent', 'bridge-reviewer', '--yolo', '--no-search'),
             files=files, gap=0, start=.02,
             turns=[[tool('ask', 'spawn_script', json.dumps({'code': CODE})),
                     tool('capped', 'spawn_script', json.dumps({
                         'code': 'return (await tools.read_file({path:"small.txt"})).text',
                         'max_output_tokens': 1,
                     }), index=1)], ['Ask bridge finished']]) as s:
        assert s.finish() == 0 and 'Ask bridge finished' in s.text, (s.text, s.stderr)
        assert len(s.requests) == 2, s.requests
        names = {entry['function']['name'] for entry in s.requests[0]['tools']}
        assert names == {'spawn_script', 'wait_script', 'cancel_script', 'read_file'}, names
        last, capped = s.requests[1]['messages'][-2:]
        assert capped['role'] == 'tool' and capped['tool_call_id'] == 'capped', capped
        cap = cell_receipt(capped['content'])
        assert cap['status'] == 'completed' and cap['output_limited'] is True and cap['output'] == '1: f', cap
        assert last['role'] == 'tool' and last['tool_call_id'] == 'ask', last
        receipt = cell_receipt(last['content'])
        assert receipt['status'] == 'completed' and not receipt.get('error'), receipt
        payload = json.loads(receipt['output'])
        assert payload == dict(names=['read_file'], detached='string', denied='unknown_tool',
                               errors=['invalid_arguments'] * 8, getterRan=False,
                               missing=[True, False], noPath=[True, False], clipped=True, again=True), payload
        assert '𐐷' not in json.dumps(s.requests, ensure_ascii=False)


if __name__ == '__main__':
    check()
    print('OK: streaming ask bridge, profile veto, malformed inputs, native error and UTF-8 reply bound')
