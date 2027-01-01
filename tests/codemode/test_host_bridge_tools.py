#!/usr/bin/env python3
"""An installed profile runs real workspace and custom JSON calls from QuickJS."""

import json
import re
import secrets
import sys

from background_fixture import approve_route
from host_bridge_fixture import (HostBridgeFixture, CODE_TOOLS, DECLARED_VALUE, DESCRIPTION, MODEL, SCHEMA,
                         SCRIPT, TOOL, calls, enable_code, last_user, receipt, require_binary,
                         send, spawn, tool_names, wire_route)


LOCAL = ('read_file', 'glob', 'grep', 'edit_file')
PROMPT = 'Use the fixture profile and Code Mode for the workspace task.'
DONE = 'The Code Mode workspace journey completed.'
NOTE = 'note.txt'
HINT = 'y/n (Esc denies)'
CODE = r'''
const names = Object.keys(tools).sort();
const descriptors = await describeTools(["fixture_echo", "edit_file", "read_file", "glob", "grep"]);
if (typeof swarm !== "undefined" && typeof swarm.run === "function")
  throw new Error("team capability was not declared");
async function use(name, args) {
  const result = await tools[name](args);
  if (result.isError !== false || result.timedOut !== false || typeof result.text !== "string")
    throw new Error(name + ": " + result.text);
  return result.text;
}
const matches = await use("glob", {pattern: "note*.txt"});
const read = await use("read_file", {path: "note.txt", start_line: 2, end_line: 2});
const grep = await use("grep", {pattern: "fixture-grep", include: "*.md", context_lines: 0});
const before = read.match(/^2: (original-[a-f0-9]+)\s*$/)[1];
if (grep.indexOf("fixture-grep ") < 0) throw new Error("missing grep match");
const find = grep.match(/fixture-grep ([a-f0-9]+)/)[1];
const after = "updated-" + before.slice("original-".length);
await use("edit_file", {path: "note.txt", old_text: before, new_text: after});
const verify = await use("read_file", {path: "note.txt", start_line: 2, end_line: 2});
const args = {text: after + '  "quoted" 茶\n' + find, count: names.length};
const echoed = JSON.parse(await use("fixture_echo", args));
const denied = await tools.fixture_echo(args);
return {names, descriptors: descriptors.map(({name, inputSchema, description}) =>
  name === "fixture_echo" ? {name, inputSchema, description} : {name, required: inputSchema.required}),
  globProof: matches.match(/note-([a-f0-9]+)\.txt/)[1],
  verify, echoed, denied};
'''


def exact_edit_modal(tty, fx, args):
    title = 'Allow edit_file?'
    tty.expect(title, timeout=7)
    tty.expect(HINT, timeout=3)
    modal = tty.screen().rsplit(title, 1)[1].split(HINT, 1)[0]
    assert 'Arguments:' in modal and 'Scope:' in modal, modal
    assert f'Edit preview: - "{args["old_text"]}"  + "{args["new_text"]}"' in modal, modal
    rows = [''.join(row) for row in tty.frame.cells]
    assert json.loads(''.join(line[2:-1] for line in rows if line.startswith('| '))) == args, modal
    tty.read(.12)
    assert fx.posts == 1, ('inference during edit approval', fx.posts)


def check(binary):
    old = 'original-' + secrets.token_hex(9)
    new = old.replace('original-', 'updated-')
    glob = secrets.token_hex(9)
    grep = secrets.token_hex(9)
    unselected = 'unselected-' + secrets.token_hex(9)
    outside = 'outside-' + secrets.token_hex(9)
    before = f'{unselected}\n{old}\nend\n'.encode()
    after = f'{unselected}\n{new}\nend\n'.encode()
    edit = {'path': NOTE, 'old_text': old, 'new_text': new}
    expected_names = sorted((*LOCAL, TOOL))
    args = {'text': f'{new}  "quoted" 茶\n{grep}', 'count': len(expected_names)}
    launch = spawn('quickjs_host_journey', CODE, label='Workspace fixture journey', max_wait=12)

    def peer(body, index):
        wire_route(body, MODEL)
        assert last_user(body) == PROMPT
        assert tool_names(body) == set((*CODE_TOOLS, *LOCAL, TOOL)), body.get('tools')
        assert [item['content'] for item in body['input'] if item.get('role') == 'user'] == [PROMPT]
        wire = json.dumps(body)
        assert all(private not in wire for private in (old, unselected, outside, SCRIPT)), wire
        observed = [item['type'] for item in body['input'] if item.get('type', '').startswith('function_call')]
        if index == 0:
            assert observed == [] and all(value not in wire for value in (new, glob, grep)), wire
            return calls(launch)
        assert index == 1 and observed == ['function_call', 'function_call_output'], observed
        cell = receipt(body, launch)
        assert cell['status'] == 'completed' and cell['cell_id'] and not cell.get('error'), cell
        payload = json.loads(cell['output'])
        assert payload['names'] == expected_names and payload['globProof'] == glob, payload
        assert payload['descriptors'] == [
            {'name': TOOL, 'description': DESCRIPTION, 'inputSchema': SCHEMA},
            {'name': 'edit_file', 'required': ['path', 'old_text', 'new_text']},
            {'name': 'read_file', 'required': ['path']},
            {'name': 'glob', 'required': ['pattern']},
            {'name': 'grep', 'required': ['pattern']},
        ], payload
        assert payload['verify'].strip() == '2: ' + new, payload
        assert payload['echoed'] == {'args': args, 'declared': DECLARED_VALUE, 'inherited': None}, payload
        assert payload['denied']['isError'] is True and payload['denied']['timedOut'] is False, payload
        assert 'denied' in payload['denied']['text'].lower(), payload
        return DONE

    with HostBridgeFixture(binary, peer, enabled=LOCAL) as fx:
        note = fx.cwd / NOTE
        note.write_bytes(before)
        (fx.cwd / f'note-{glob}.txt').write_text('A synthetic glob match.\n', encoding='utf-8')
        sibling = fx.root / NOTE
        sibling.write_text(outside + '\n', encoding='utf-8')
        (fx.cwd / 'grep.md').write_text(f'{unselected}\nfixture-grep {grep}\n', encoding='utf-8')
        manifest = (fx.bundle / 'agent.yaml').read_bytes()
        with fx.launch() as tty:
            disclosure = enable_code(tty, fx)
            roster = disclosure.split('Inside JavaScript: ', 1)[1].splitlines()[0]
            assert sorted(roster.split(', ')) == expected_names, disclosure
            send(tty, PROMPT)
            exact_edit_modal(tty, fx, edit)
            assert note.read_bytes() == before and not fx.invocations(), 'effect before edit approval'
            tty.send(b'y')
            scope = approve_route(tty, fx, TOOL, args, 1,
                                  contains=(f'Script: {SCRIPT}', 'SHA-256:', 'Timeout: 3s'), decision=b'')
            assert re.search(r'SHA-256:\s*[0-9a-f]{64}\b', scope), scope
            assert note.read_bytes() == after and not fx.invocations(), 'effect before script approval'
            tty.send(b'y')
            approve_route(tty, fx, TOOL, args, 1, contains=(f'Script: {SCRIPT}',), decision=b'')
            assert fx.invocations() == [args], 'first custom tool approval did not execute exactly once'
            tty.send(b'n')
            tty.expect(DONE, timeout=8)
            tty.expect_idle(timeout=5)
            assert fx.posts == 2 and fx.invocations() == [args], 'denied custom tool was replayed or executed'
            assert note.read_bytes() == after and sibling.read_text(encoding='utf-8') == outside + '\n'
            assert (fx.bundle / 'agent.yaml').read_bytes() == manifest
            send(tty, '/quit')


if __name__ == '__main__':
    check(require_binary(sys.argv))
    print('OK: QuickJS workspace reads, approved edit, and exact per-call custom JSON approval in a real PTY')
