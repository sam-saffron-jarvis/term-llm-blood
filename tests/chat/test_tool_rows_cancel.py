#!/usr/bin/env python3
"""Keep completed inline activity and tool context on cancel, not a failed reply."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

from chat_session_fixture import OfflineChat


SOURCE = 'fare.rb'
TOOL = 'read_file'
RECEIPT = 'SYNTHETIC_READ_BODY'
PROMPT = 'Check the sample fare calculation'
PARTIAL = 'Slow round partial'
DRAFT = 'Start a separate calculation'
ANSWER = 'The separate calculation is ready.'
ROW = f'● {TOOL} ({SOURCE})'


def check_collapsed(screen):
    assert screen.count(ROW) == 1, screen
    line, = [line for line in screen.splitlines() if ROW in line]
    assert 'cancelled' not in line.lower() and 'failed' not in line.lower(), screen
    assert f'○ {TOOL}' not in screen and RECEIPT not in screen, screen


def dialogue(request):
    return [message for message in request['messages']
            if message['role'] not in ('system', 'developer')]


def run(binary, root):
    with OfflineChat(binary, root, rows=34, cols=100) as fixture:
        (fixture.cwd / SOURCE).write_text(RECEIPT + '\n', encoding='utf-8')
        fixture.tool(TOOL, {'path': SOURCE})
        fixture.stall(PARTIAL)
        fixture.reply(ANSWER)

        with fixture.launch('--tools', TOOL) as tty:
            tty.expect_idle()
            tty.send((PROMPT + '\r').encode())
            tty.expect(PARTIAL)
            initial = fixture.wait_request(0)
            slow = fixture.wait_request(1)
            assert dialogue(initial) == [{'role': 'user', 'content': PROMPT}], initial
            assert slow['messages'][:-2] == initial['messages'], slow
            call_message, result = slow['messages'][-2:]
            assert call_message['role'] == 'assistant' and result['role'] == 'tool', slow
            call, = call_message['tool_calls']
            assert call['function']['name'] == TOOL, call
            assert json.loads(call['function']['arguments']) == {'path': SOURCE}, call
            assert result['tool_call_id'] == call['id'] and RECEIPT in result['content'], result

            # Ctrl-C interrupts inference rather than the already-finished local read.
            check_collapsed(tty.screen())
            tty.send(DRAFT.encode())
            tty.expect(DRAFT)
            tty.send(b'\x03')
            tty.expect('Cancelled')
            cancelled = tty.screen()
            check_collapsed(cancelled)
            assert DRAFT in cancelled and 'esc to cancel' not in cancelled, cancelled
            assert cancelled.index(PROMPT) < cancelled.index(ROW) < cancelled.index('Cancelled'), cancelled

            tty.send(b'\r')
            tty.expect(ANSWER)
            next_request = fixture.wait_request(2)
            assert dialogue(next_request) == dialogue(slow) + [
                {'role': 'user', 'content': DRAFT},
            ], next_request
            assert PARTIAL not in json.dumps(next_request), next_request
            tty.expect_idle()
            finished = tty.screen()
            check_collapsed(finished)
            assert finished.index(ROW) < finished.index(DRAFT) < finished.index(ANSWER), finished
            assert 'esc to cancel' not in finished, finished

            # The failed turn remains unsaved. The successful next turn is
            # saved normally, with no carried-over tool names.
            with closing(sqlite3.connect(fixture.db.as_uri() + '?mode=ro', uri=True)) as db:
                turns = db.execute(
                    "SELECT u.text_content, a.text_content, coalesce(mt.value, '[]') "
                    "FROM sessions s "
                    "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
                    "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
                    "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1)"
                ).fetchall()
            assert len(turns) == 1, turns
            user, assistant, tools = turns[0]
            assert (user, assistant, json.loads(tools)) == (DRAFT, ANSWER, []), turns
            tty.send(b'/quit\r')

        assert len(fixture.requests) == 3, fixture.requests


if __name__ == '__main__':
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='blood-cancel-') as root:
        run(binary, Path(root))
    print('OK: completed tool activity survives cancellation in both the UI and next request')
