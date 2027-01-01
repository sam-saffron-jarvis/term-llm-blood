#!/usr/bin/env python3
"""Real approved edit and bounded search pairs across compaction/cold resume."""

import json
import secrets
import sys

from continuity_fixture import (
    ContinuityFixture, calls, enable_continuity, enable_profile, last_user, replay,
    require_binary, send, tool_names,
)
from test_continuity_journey import watch_workspace, MOVED_TO, OPEN


TOOLS = ('edit_file', 'glob', 'grep')
OMITTED = '[Completed historical call; result text omitted by continuity.]'
PROMPT = 'Update the marker and verify the report.'
FOLLOWUP = 'What did the report say?'
COLD = 'Recall the report from our saved exchange.'


def journey(binary):
    evidence = ' '.join(f'{secrets.randbelow(10000):04d}' for _ in range(5))
    live_only = secrets.token_hex(12)
    oversized = 'Oversize ' + secrets.token_hex(12)
    matches = f'Shoreline evidence {evidence}'
    edit = ('call_edit_marker', 'edit_file', {
        'path': 'marker.txt', 'old_text': 'Initial marker', 'new_text': 'Updated marker',
    })
    listing = ('call_glob_report', 'glob', {'pattern': 'report-*.txt'})
    search = ('call_grep_report', 'grep', {
        'pattern': 'Shoreline', 'path': 'report-main.txt', 'context_lines': 1, 'max_results': 4,
    })
    private_listing = ('call_glob_private', 'glob', {'pattern': '*sample.txt'})
    private_search = ('call_grep_private', 'grep', {
        'pattern': 'Hidden', 'path': 'other.txt', 'context_lines': 0,
    })
    large = ('call_grep_large', 'grep', {'pattern': 'Oversize', 'path': 'big', 'context_lines': 0})
    specs = (edit, listing, search, private_listing, private_search, large)
    earlier = [f'Review draft agenda {i}.' for i in range(1, 6)]
    edited = 'Edited marker.txt: replaced 1 lines with 1 lines.'
    live_receipts = {}

    def durable(body):
        root = str(fx.cwd) + '/'
        # One six-call assistant round followed by six results, exactly as
        # in the native live packet. Check order, uniqueness and adjacency
        # of the whole group rather than assuming six serial single calls.
        items = body['input']
        ids = [(i, item['type'], item.get('call_id')) for i, item in enumerate(items)
               if item['type'] in ('function_call', 'function_call_output')]
        assert [(kind, key) for _, kind, key in ids] == [
            (kind, spec[0]) for kind in ('function_call', 'function_call_output') for spec in specs], ids
        assert [i for i, _, _ in ids] == list(range(ids[0][0], ids[0][0] + len(ids)))
        results = {spec[0]: replay(body, spec) for spec in specs}
        assert results[edit[0]] == edited
        for spec in (listing, search):
            assert results[spec[0]] == live_receipts[spec[0]].removeprefix(
                f'[paths relative to: {fx.cwd}]\n').replace(root, '')
        for spec in (private_listing, private_search, large):
            assert results[spec[0]] == OMITTED, results[spec[0]]
        check = json.dumps(items)
        assert check.count(evidence) == 1 and items[-1]['role'] == 'user'
        for hidden in (root, live_only, oversized, 'password-sample.txt'):
            assert hidden not in check
        return results[search[0]]

    def peer(body, index):
        assert body['store'] is False
        prompt = last_user(body)
        if index < len(earlier):
            assert prompt == earlier[index] and tool_names(body) == set(TOOLS)
            return ('Provisional discussion only. ' * 55) + f'Agenda {index + 1} reviewed.'
        step = index - len(earlier)
        if step == 0:
            assert tool_names(body) == set(TOOLS) and prompt == PROMPT
            assert evidence not in json.dumps(body)
            return calls(*specs)
        if step == 1:
            assert tool_names(body) == set(TOOLS) and prompt == PROMPT
            receipts = {spec[0]: replay(body, spec) for spec in specs}
            root = str(fx.cwd) + '/'
            assert receipts[edit[0]] == f"Edited {(fx.cwd / 'marker.txt').resolve()}: replaced 1 lines with 1 lines."
            assert receipts[listing[0]].endswith(root + 'report-main.txt')
            assert receipts[search[0]] == (
                f'[paths relative to: {fx.cwd}]\n1 match in 1 file\n\n'
                f'report-main.txt (1 match):\n  1: Opening note\n> 2: {matches}\n  3: Closing note\n'
            ), receipts[search[0]]
            assert (root + 'password-sample.txt') in receipts[private_listing[0]]
            assert live_only in receipts[private_search[0]]
            assert oversized in receipts[large[0]] and len(receipts[large[0]]) > 4096
            live_receipts.update(receipts)
            return 'Marker updated; report verified.'
        if step == 2:
            assert prompt == FOLLOWUP and tool_names(body) == set(TOOLS)
            durable(body)
            return 'The saved report is available.'
        assert step == 3 and prompt == COLD and not tool_names(body)
        proof, = (line.removeprefix('> 2: ') for line in durable(body).splitlines()
                  if line.startswith('> 2: '))
        return 'Recovered observation: ' + proof

    with ContinuityFixture(binary, peer, enabled=TOOLS) as fx:
        marker = fx.cwd / 'marker.txt'
        files = {
            'marker.txt': 'Initial marker\n',
            'report-main.txt': f'Opening note\n{matches}\nClosing note\n',
            'password-sample.txt': 'Fixture-only unrelated content.\n',
            'other.txt': f'Hidden api_key={live_only}\n',
        }
        for name, content in files.items():
            (fx.cwd / name).write_text(content, encoding='utf-8')
        # The Go formatter clips each displayed row to 120 characters and
        # displays at most ten matches per file; exceed the durable limit
        # with multiple files, not an exceptionally long individual line.
        (fx.cwd / 'big').mkdir()
        for i in range(4):
            name = f'big/block-{i}.txt'
            files[name] = (oversized + ' ' + 'x' * 800 + '\n') * 10
            (fx.cwd / name).write_text(files[name], encoding='utf-8')
        with watch_workspace(fx.cwd) as events:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                enable_continuity(tty, fx)
                for index, prompt in enumerate(earlier, 1):
                    send(tty, prompt)
                    tty.expect(f'Agenda {index} reviewed.', timeout=5)
                    tty.expect_idle(timeout=5)
                send(tty, PROMPT)
                tty.expect('Allow edit_file?', timeout=5)
                tty.expect('y/n (Esc denies)', timeout=3)
                screen = tty.screen()
                assert all(s in screen for s in ('marker.txt', 'Initial marker', 'Updated marker')), screen
                assert marker.read_text(encoding='utf-8') == files['marker.txt']
                assert fx.posts == len(earlier) + 1
                events()
                tty.send(b'y')
                tty.expect('Marker updated; report verified.', timeout=8)
                tty.expect_idle(timeout=5)
                observed = events()
                assert [mask for name, mask in observed if name == marker.name and mask & MOVED_TO] == [MOVED_TO]
                assert any(name == 'report-main.txt' and mask & OPEN for name, mask in observed)
                assert marker.read_text(encoding='utf-8') == 'Updated marker\n'
                for name in files:
                    if name != marker.name:
                        (fx.cwd / name).unlink()
                events()
                send(tty, '/compact')
                tty.expect('Compacted working context', timeout=5)
                tty.expect_idle(timeout=5)
                send(tty, FOLLOWUP)
                tty.expect('The saved report is available.', timeout=5)
                tty.expect_idle(timeout=5)
                send(tty, '/quit')
            assert tty.code == 0 and fx.posts == len(earlier) + 3
            session_id = fx.session_id()
            with fx.launch('--resume=' + session_id, agent=None) as resumed:
                resumed.expect_idle(timeout=5)
                assert fx.posts == len(earlier) + 3
                send(resumed, COLD)
                resumed.expect('Recovered observation: ' + matches, timeout=6)
                resumed.expect_idle(timeout=5)
                send(resumed, '/quit')
            assert resumed.code == 0 and fx.posts == len(earlier) + 4
            assert not [(name, mask) for name, mask in events() if name in files]
    print('OK: real edit, glob and grep retained once after compaction and cold resume; private/oversize omitted')


if __name__ == '__main__':
    journey(require_binary(sys.argv))
