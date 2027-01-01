#!/usr/bin/env python3
"""Run: python3 -B tests/chat/test_tool_rows_shell.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import os

from chat_session_fixture import OfflineChat


def approve(tty, fixture, index, command):
    tty.expect('y/n (Esc denies)')
    screen = tty.screen()
    assert 'Allow shell?' in screen, screen
    assert '"command"' in screen and f'"{command}"' in screen, screen
    # Withhold approval and listen for a follow-up inference, which would mean
    # the turn advanced past the tool without our decision.
    with fixture.cv:
        advanced = fixture.cv.wait_for(lambda: len(fixture.requests) > index + 1,
                                       timeout=0.2)
        assert not advanced, ('shell advanced without approval', fixture.requests)
    tty.send(b'y')


def receipt(fixture, index, command):
    request = fixture.wait_request(index + 1)
    assistant, result = request['messages'][-2:]
    assert assistant['role'] == 'assistant' and result['role'] == 'tool', request
    call, = assistant['tool_calls']
    assert call['id'] == result['tool_call_id'] == f'call-{index}', request
    assert call['function']['name'] == 'shell', call
    assert json.loads(call['function']['arguments']) == {'command': command}, call
    return result['content'].strip()


def main(binary):
    first = 'Failure check complete.'
    second = 'Directory check complete.'
    with (
        TemporaryDirectory(prefix='a10-shell-') as tmp,
        OfflineChat(binary, Path(tmp), cols=100, rows=30) as fixture,
    ):
        fixture.tool('shell', {'command': 'false'})
        fixture.reply(first)
        fixture.tool('shell', {'command': 'pwd'})
        fixture.reply(second)

        # The approved command waits for input, so the in-flight screen is observable.
        gate = fixture.cwd / 'gate'
        os.mkfifo(gate)
        command = 'head -n 1 gate'
        fixture.tool('shell', {'command': command})
        fixture.reply('Gate passed.')
        with fixture.launch("--approval", "prompt", '--tools', 'shell') as tty:
            tty.expect_idle()
            tty.send(b'Check the failing command.\r')
            approve(tty, fixture, 0, 'false')
            failed_receipt = receipt(fixture, 0, 'false')
            assert failed_receipt == 'exit_code: 1', failed_receipt
            tty.expect_idle()

            tty.send(b'Check the working directory.\r')
            approve(tty, fixture, 2, 'pwd')
            cwd = str(fixture.cwd.resolve())
            pwd_receipt = receipt(fixture, 2, 'pwd').splitlines()
            assert pwd_receipt[:2] == ['stdout:', cwd], pwd_receipt
            assert pwd_receipt[-1] == 'exit_code: 0', pwd_receipt
            tty.expect_idle()

            screen = tty.screen()
            rows = screen.splitlines()
            failed, = (i for i, row in enumerate(rows) if '● shell (false)' in row)
            passed, = (i for i, row in enumerate(rows) if '● shell (pwd)' in row)
            assert 'failed' in rows[failed], screen
            assert 'failed' not in rows[passed], screen
            assert failed < screen_line(rows, first) < passed < screen_line(rows, second), screen
            for marker in ('Allow shell?', '○ shell', 'exit_code:', 'stdout:', cwd):
                assert marker not in screen, screen
            with gate.open('r+b', buffering=0) as fifo:
                tty.send(b'Check a slow command.\r')
                approve(tty, fixture, 4, command)
                tty.expect('○ shell')
                screen = tty.screen()
                assert 'Allow shell?' not in screen and 'y/n' not in screen, screen
                assert len(fixture.requests) == 5
                fifo.write(b'gate-open\n')
                assert 'gate-open' in receipt(fixture, 4, command)
            tty.expect_idle()
            assert '○ shell' not in tty.screen() and 'gate-open' not in tty.screen()
            tty.send(b'/quit\r')
        assert len(fixture.requests) == 6, fixture.requests


def screen_line(rows, text):
    index, = (i for i, row in enumerate(rows) if text in row)
    return index


if __name__ == '__main__':
    main(sys.argv[1])
    print('OK: shell approvals preserve distinct failed and successful inline summaries')
