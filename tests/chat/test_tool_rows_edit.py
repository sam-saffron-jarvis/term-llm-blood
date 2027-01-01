#!/usr/bin/env python3
"""Check collapsed edit_file rows in live chat with an offline provider fixture.

Run with python3 -B tests/chat/test_tool_rows_edit.py /absolute/path/to/term-llm.
"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


TOOL = 'edit_file'
DENIED = 'The first review is complete.'
APPROVED = 'The second review is complete.'


def check_approval(tty, fixture, index, args):
    fixture.wait_request(index)
    tty.expect('Allow edit_file?')
    tty.expect('y/n')
    screen = tty.screen()
    assert 'Arguments:' in screen, screen
    for key, value in args.items():
        assert json.dumps(key) in screen and json.dumps(value) in screen, screen
    assert len(fixture.requests) == index + 1, fixture.requests


def receipt(request, index, args):
    call_message, result = request['messages'][-2:]
    assert call_message['role'] == 'assistant', call_message
    call, = call_message['tool_calls']
    assert call['id'] == f'call-{index}', call
    assert call['function']['name'] == TOOL, call
    assert json.loads(call['function']['arguments']) == args, call
    assert result['role'] == 'tool' and result['tool_call_id'] == call['id'], result
    return result['content']


def check_collapsed(screen, *args, with_diff=False):
    rows = [(i, row.strip()) for i, row in enumerate(screen.splitlines())
            if row.strip().startswith(('● edit_file', '○ edit_file'))]
    assert len(rows) == len(args), screen
    for (_, row), call in zip(rows, args):
        assert row.startswith('● edit_file ('), screen
        assert Path(call['path']).name + ')' in row, screen
    for call in (args[:-1] if with_diff else args):
        assert call['old_text'] not in screen and call['new_text'] not in screen, screen
    assert 'Allow edit_file?' not in screen and 'Arguments:' not in screen, screen
    return rows


def check(binary, root):
    with OfflineChat(binary, root, rows=32, cols=120) as fixture:
        refused = fixture.cwd / 'first-note.txt'
        edited = fixture.cwd / 'second-note.txt'
        before_first, after_first = 'Amber Orchid 41', 'Copper Willow 52'
        before_second, after_second = 'Violet Lantern 63', 'Silver Meadow 74'

        def contents(line):
            return f'header\n{line}\nfooter\n'.encode('utf-8')

        refused.write_bytes(contents(before_first))
        edited.write_bytes(contents(before_second))
        deny_args = dict(path=str(refused), old_text=before_first, new_text=after_first)
        allow_args = dict(path=str(edited), old_text=before_second, new_text=after_second)
        fixture.tool(TOOL, deny_args)
        fixture.reply(DENIED)
        fixture.tool(TOOL, allow_args)
        fixture.reply(APPROVED)

        with fixture.launch("--approval", "prompt", '--tools', TOOL) as tty:
            tty.expect_idle()
            tty.send(b'Review the first proposed change.\r')
            check_approval(tty, fixture, 0, deny_args)
            assert refused.read_bytes() == contents(before_first)
            tty.send(b'n')
            result = receipt(fixture.wait_request(1), 0, deny_args)
            assert 'denied' in result.lower(), result
            tty.expect(DENIED)
            tty.expect_idle()
            screen = tty.screen()
            (denied_index, denied_row), = check_collapsed(screen, deny_args)
            assert 'denied' in denied_row.lower(), screen
            assert denied_index < next(i for i, line in enumerate(screen.splitlines())
                                       if DENIED in line), screen
            assert refused.read_bytes() == contents(before_first)

            tty.send(b'Review the second proposed change.\r')
            check_approval(tty, fixture, 2, allow_args)
            assert edited.read_bytes() == contents(before_second)
            tty.send(b'y')
            result = receipt(fixture.wait_request(3), 2, allow_args)
            assert result == f'Edited {edited.resolve()}: replaced 1 lines with 1 lines.', result
            tty.expect(APPROVED)
            tty.expect_idle()
            screen = tty.screen()
            (denied_index, denied_row), (success_index, success_row) = check_collapsed(
                screen, deny_args, allow_args, with_diff=True)
            assert 'denied' in denied_row.lower(), screen
            assert not any(status in success_row.lower() for status in (
                'denied', 'failed', 'cancelled', 'pending', 'running')), screen
            lines = screen.splitlines()
            first_answer = next(i for i, line in enumerate(lines) if DENIED in line)
            second_answer = next(i for i, line in enumerate(lines) if APPROVED in line)
            diff_header = next(i for i, line in enumerate(lines) if f"Edit: {edited.resolve()}" in line)
            assert denied_index < first_answer < success_index < diff_header < second_answer, screen
            assert f"2- {before_second}" in screen and f"2+ {after_second}" in screen, screen
            assert f"Edit: {refused.resolve()}" not in screen, screen
            # The native comparison is a presentation event, not model text.
            assert f"2- {before_second}" not in json.dumps(fixture.requests[3]), fixture.requests[3]
            assert result not in screen, screen
            assert refused.read_bytes() == contents(before_first)
            assert edited.read_bytes() == contents(after_second)
            tty.send(b'/quit\r')

        assert len(fixture.requests) == 4, fixture.requests
        assert refused.read_bytes() == contents(before_first)
        assert edited.read_bytes() == contents(after_second)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with TemporaryDirectory(prefix='edit-') as temporary:
        check(sys.argv[1], Path(temporary).resolve())
    print('OK: collapsed edit_file rows persist and reflect the denied and approved file states')
