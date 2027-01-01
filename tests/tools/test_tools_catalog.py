#!/usr/bin/env python3
"""Run with: python3 -B tests/tools/test_tools_catalog.py ./term-llm

Integrated CLI regression for --tools selection in both chat and ask. The
synthetic loopback provider only returns plain text, so no tool is ever called;
the assertions inspect the advertised tool catalog on the wire.
"""

import json
import time
from pathlib import Path

from ask_driver import Ask
from chat_driver import Chat


# tools.StandardToolNames in the pinned Go registry is also the explicit
# selection order of chat --tools all. manage_workspace is added by the host.
STANDARD = [
    'read_file', 'write_file', 'edit_file', 'unified_diff', 'shell', 'grep',
    'glob', 'view_image', 'show_media', 'image_generate', 'ask_user',
    'spawn_agent', 'wait_agent', 'continue_agent', 'cancel_agent',
    'list_agents', 'queue_agent', 'wait_for_jobs', 'run_agent_script',
    'initiate_handover',
]
SCHEMA_DIR = Path(__file__).resolve().parents[1] / 'testdata' / 'tool_schemas'
GO_DEFINITIONS = {
    tool['function']['name']: tool
    for path in SCHEMA_DIR.glob('*.json')
    for tool in json.loads(path.read_text(encoding='utf-8'))
}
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
    assert names == expected, (names, expected)
    for entry in request.get('tools') or []:
        name = entry['function']['name']
        assert entry == GO_DEFINITIONS[name], (entry, GO_DEFINITIONS[name])
    messages = request.get('messages') or []
    assert not any(message.get('role') == 'tool' for message in messages), messages
    assert not any(message.get('tool_calls') for message in messages), messages


def check_chat(selection, expected):
    with Chat(args=('--no-search', '--tools', selection), turns=[[FINAL]],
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
        ('all', STANDARD + ['manage_workspace']),
        ('write_file,read_file', ['write_file', 'read_file', 'manage_workspace']),
        ('read_file', ['read_file', 'manage_workspace']),
        ('none', []),
    ]
    for selection, chat_order in cases:
        check_chat(selection, chat_order)
        check_ask(selection, sorted(chat_order))
    print('OK: both surfaces advertise the pinned Go schemas in request order')


if __name__ == '__main__':
    main()
