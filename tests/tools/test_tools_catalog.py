#!/usr/bin/env python3
"""Run with: python3 -B tests/tools/test_tools_catalog.py ./term-llm

Integrated CLI regression for --tools selection in both chat and ask. The
synthetic loopback provider only returns plain text, so no tool is ever called;
the assertions inspect the advertised tool catalog on the wire.
"""

import time

from ask_driver import Ask
from chat_driver import Chat


ALL_TOOL_NAMES = [
    'ask_user',
    'cancel_agent',
    'continue_agent',
    'edit_file',
    'glob',
    'grep',
    'image_generate',
    'initiate_handover',
    'list_agents',
    'manage_workspace',
    'queue_agent',
    'read_file',
    'run_agent_script',
    'shell',
    'show_media',
    'spawn_agent',
    'unified_diff',
    'view_image',
    'wait_agent',
    'wait_for_jobs',
    'write_file',
]
FINAL = 'Final OK'


def advertised_tools(request):
    tools = request.get('tools') or []
    names = []
    for entry in tools:
        assert entry.get('type') == 'function', entry
        function = entry.get('function')
        assert isinstance(function, dict), entry
        assert isinstance(function.get('name'), str) and function['name'], entry
        assert isinstance(function.get('parameters'), dict), entry
        names.append(function['name'])
    assert len(names) == len(set(names)), names
    return names


def check_request(request, expected):
    names = advertised_tools(request)
    assert len(names) == len(expected), (names, expected, request)
    assert set(names) == set(expected), (names, expected, request)
    messages = request.get('messages') or []
    assert not any(message.get('role') == 'tool' for message in messages), messages
    assert not any(message.get('tool_calls') for message in messages), messages


def check_chat(selection, expected):
    with Chat(args=('--tools', selection), turns=[[FINAL]],
              start=.02, gap=.01) as s:
        s.send('hello\r')
        s.expect(FINAL, timeout=6)
        limit = time.monotonic() + 5
        while not s.requests and time.monotonic() < limit:
            s.read(.02)
        assert len(s.requests) == 1, s.requests
        check_request(s.requests[0], expected)
        assert s.quit() == 0, s.text[-900:]


def check_ask(selection, expected):
    with Ask(args=['--tools', selection], turns=[[FINAL]], question='hello',
             start=.02, gap=.01) as s:
        assert s.finish() == 0, (s.stdout, s.stderr, s.requests)
        assert len(s.requests) == 1, s.requests
        check_request(s.requests[0], expected)
        assert FINAL.encode() in s.stdout, s.stdout


def main():
    cases = [
        ('all', ALL_TOOL_NAMES),
        ('read_file', ['read_file']),
        ('none', []),
    ]
    for selection, expected in cases:
        check_chat(selection, expected)
        check_ask(selection, expected)
    print('OK: chat and ask advertise all 21, individual, and no tools without calls')


if __name__ == '__main__':
    main()
