#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_lifecycle.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


FIRST = 'Check the fare fixture.'
FIRST_ANSWER = 'The fare fixture was checked.'
FOLLOWUP = 'Give me a plain acknowledgement.'
FOLLOWUP_ANSWER = 'Understood, no further action.'
FRESH = 'Say hello to the new conversation.'
FRESH_ANSWER = 'Hello from the fresh conversation.'
CANARY = 'private-file-output-2748'
ROW = '● read_file (fare.rb)'


def dialogue(request):
    return [(message['role'], message.get('content')) for message in request['messages']
            if message['role'] != 'system']


def assert_plain_request(request, initial, expected, call_id):
    assert dialogue(request) == expected, request
    # Explicit tools remain available after /new; prior context and presentation do not.
    assert request.get('tools') == initial.get('tools'), request
    assert request.get('tool_choice') == initial.get('tool_choice'), request
    assert request.get('parallel_tool_calls') == initial.get('parallel_tool_calls'), request
    wire = json.dumps(request)
    for field in ('tool_calls', 'tool_call_id', 'tool_rows', 'skipped_tools'):
        assert json.dumps(field) not in wire, (field, request)
    for marker in ('fare.rb', CANARY, call_id):
        assert marker not in wire, (marker, request)


def assert_order(screen, *markers):
    for marker in markers:
        assert screen.count(marker) == 1, (marker, screen)
    offsets = [screen.index(marker) for marker in markers]
    assert offsets == sorted(offsets), screen
    assert CANARY not in screen, screen


def check_lifecycle(binary):
    with TemporaryDirectory(prefix='lifecycle-') as temp:
        with OfflineChat(binary, Path(temp), rows=32, cols=100) as chat:
            fare = chat.cwd / 'fare.rb'
            fare.write_text(CANARY + '\n', encoding='utf-8')
            chat.tool('read_file', {'path': 'fare.rb'})
            chat.reply(FIRST_ANSWER)
            chat.reply(FOLLOWUP_ANSWER)
            chat.reply(FRESH_ANSWER)

            with chat.launch('--no-search', '--tools', 'read_file') as tty:
                tty.expect('Type a message...')
                tty.send(FIRST.encode() + b'\r')
                tty.expect_idle()
                initial = chat.wait_request(0)
                continuation = chat.wait_request(1)
                assert {tool['function']['name'] for tool in initial['tools']} == {
                    'manage_workspace', 'read_file',
                }, initial
                call_message, result = continuation['messages'][-2:]
                call, = call_message['tool_calls']
                assert call['function']['name'] == 'read_file', call
                assert result['role'] == 'tool' and result['tool_call_id'] == call['id'], result
                assert CANARY in result['content'], result
                assert_order(tty.screen(), FIRST, ROW, FIRST_ANSWER)

                tty.send(FOLLOWUP.encode() + b'\r')
                tty.expect_idle()
                followup = chat.wait_request(2)
                assert followup['messages'] == continuation['messages'] + [
                    {'role': 'assistant', 'content': FIRST_ANSWER},
                    {'role': 'user', 'content': FOLLOWUP},
                ], followup
                for field in ('tool_rows', 'skipped_tools'):
                    assert json.dumps(field) not in json.dumps(followup), followup
                assert_order(tty.screen(), FIRST, ROW, FIRST_ANSWER, FOLLOWUP, FOLLOWUP_ANSWER)

                tty.send(b'/new\r')
                tty.expect("No messages yet.")
                tty.expect_idle()
                for marker in (ROW, FIRST, FIRST_ANSWER, FOLLOWUP, FOLLOWUP_ANSWER, CANARY):
                    screen = tty.screen()
                    assert marker not in screen, (marker, screen)
                assert len(chat.requests) == 3, chat.requests

                tty.send(FRESH.encode() + b'\r')
                tty.expect_idle()
                fresh = chat.wait_request(3)
                assert_plain_request(fresh, initial, [('user', FRESH)], call['id'])
                screen = tty.screen()
                assert_order(screen, FRESH, FRESH_ANSWER)
                assert ROW not in screen, screen
                tty.send(b'/quit\r')

            assert len(chat.requests) == 4, chat.requests
            assert fare.read_text(encoding='utf-8') == CANARY + '\n'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check_lifecycle(sys.argv[1])
    print('OK: complete tool rounds replay in the current conversation and are cleared by /new')
