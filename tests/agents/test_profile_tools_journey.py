#!/usr/bin/env python3
"""Installed-profile tool opt-in through real PTY chat and loopback inference."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat
from profile_tools_fixture import (AGENT, INSPECT_ARGS, INSPECT_RECEIPT, INSPECT_RESULT,
                         LOCAL_TOOLS, MEMORY_TOOLS, PLATFORM, RECALL_ARGS,
                         RECALL_RECEIPT, RECALL_RESULT, STARTUP_PROMPT, SYSTEM, install)
from test_profile_scope_journey import COLS, ROWS, Transcript


PROMPT = 'Recall the exhibit and update the workspace catalogue.'
ANSWER = 'The updated exhibit catalogue is ready.'
FOLLOWUP = 'Which catalogue did you update?'
FOLLOWUP_ANSWER = 'I updated the workspace exhibit catalogue.'
FILE = 'exhibit.txt'
OLD, NEW, OTHER = 'Original exhibit', 'Revised exhibit', 'Read-only appendix'
OUTPUT, OUTPUT_TEXT = 'catalogue.txt', 'Revised catalogue\n'
SHELL_FILE, SHELL_TEXT = 'shell-receipt.txt', 'Approved shell'
STEPS = (
    ('memory_recall', RECALL_ARGS, 'recent beacon'),
    ('memory_inspect', INSPECT_ARGS, INSPECT_ARGS['path']),
    ('read_file', {'path': FILE}, None),
    ('glob', {'pattern': 'exhib*.txt'}, None),
    ('grep', {'pattern': 'original exhibit', 'path': FILE, 'context_lines': 0}, None),
    ('edit_file', {'path': FILE, 'old_text': OLD, 'new_text': NEW}, NEW),
    ('write_file', {'path': OUTPUT, 'content': OUTPUT_TEXT}, OUTPUT),
    ('shell', {'command': "printf 'Approved shell' > shell-receipt.txt; printf 'Approved shell'"},
     'shell-receipt.txt'),
)


def schemas(body):
    tools = body.get('tools', [])
    defs = {tool['function']['name']: tool['function']['parameters'] for tool in tools
            if tool['type'] == 'function'}
    assert len(defs) == len(tools), tools
    return defs


def approve(tty, fixture, index, name, arg_canary, verify_pending):
    tty.expect(f'Allow {name}?')
    tty.expect('y/n (Esc denies)')
    screen = tty.screen()
    assert 'Arguments:' in screen and arg_canary in screen, screen
    with fixture.cv:
        assert not fixture.cv.wait_for(lambda: len(fixture.requests) > index + 1, timeout=.15), name
    verify_pending()
    tty.send(b'y')


def tool_result(before, after, index, name, args):
    assert after['messages'][:-2] == before['messages'], after['messages']
    assistant, result = after['messages'][-2:]
    call, = assistant['tool_calls']
    assert assistant['role'] == 'assistant' and call['type'] == 'function', assistant
    assert call['id'] == result['tool_call_id'] == f'call-{index}', (call, result)
    assert call['function']['name'] == name, call
    assert json.loads(call['function']['arguments']) == args, call
    assert result['role'] == 'tool', result
    return result['content']


def journey(binary, root):
    with OfflineChat(binary, root, rows=ROWS, cols=COLS) as fixture:
        bundle = install(fixture, root)
        note = fixture.cwd / FILE
        note.write_text(f'{OLD}\n{OTHER}', encoding='utf-8')
        for name, args, _ in STEPS:
            fixture.tool(name, args)
        fixture.reply(ANSWER)
        fixture.reply(FOLLOWUP_ANSWER)

        def absent(path):
            assert not path.exists(), f'{path.name} created before approval'

        pending = {
            'memory_recall': lambda: absent(fixture.home / RECALL_RECEIPT),
            'memory_inspect': lambda: absent(fixture.home / INSPECT_RECEIPT),
            'edit_file': lambda: verify_note(OLD),
            'write_file': lambda: absent(fixture.cwd / OUTPUT),
            'shell': lambda: absent(fixture.cwd / SHELL_FILE),
        }

        def verify_note(first):
            assert note.read_text(encoding='utf-8') == f'{first}\n{OTHER}'

        with fixture.launch(f'@{AGENT}') as tty:
            tty.frame = transcript = Transcript()
            tty.expect(STARTUP_PROMPT)
            shown = tty.screen()
            assert all(name in shown for name in (*LOCAL_TOOLS, *MEMORY_TOOLS)), shown
            assert 'memory_write' not in shown and str(bundle) not in shown, shown
            assert not fixture.requests, 'inference before consent'
            for action in pending.values():
                action()
            tty.send(b'y')
            tty.expect_idle()
            assert not fixture.requests, 'consent initiated inference'
            startup = transcript.visible_history()
            assert 'Session tools enabled:' in startup, startup
            _, notice, inactive = startup.partition('Agent features inactive in native chat:')
            assert notice, startup
            inactive_labels = set(inactive.splitlines()[0].strip().split(', '))
            assert {'other custom tools', 'shell auto-run and allowlist'} <= inactive_labels, inactive
            tty.send(f'{PROMPT}\r'.encode())
            initial = fixture.wait_request(0)
            definitions = schemas(initial)
            assert set(definitions) == {*LOCAL_TOOLS, *MEMORY_TOOLS}, definitions
            for name, required, allowed in (
                ('memory_recall', 'queries', {'queries', 'mode', 'path_prefix', 'max_chars'}),
                ('memory_inspect', 'path', {'path'}),
            ):
                schema = definitions[name]
                assert schema['type'] == 'object' and schema['additionalProperties'] is False, schema
                assert schema['required'] == [required] and set(schema['properties']) == allowed, schema
            messages = initial['messages']
            assert messages[-1] == {'role': 'user', 'content': PROMPT}, messages
            system = '\n'.join(item['content'] for item in messages if item['role'] == 'system')
            assert SYSTEM in system and PLATFORM in system, system
            assert 'Session tools enabled:' in system and 'Inactive profile features:' in system, system
            wire = json.dumps(initial)
            for private in ('MEMORY_AGENT', 'scripts/memory_', 'AMBIENT_SECRET', str(bundle)):
                assert private not in wire, private

            results = {}
            previous = initial
            for index, (name, args, arg_canary) in enumerate(STEPS):
                if arg_canary is not None:
                    approve(tty, fixture, index, name, arg_canary, pending[name])
                after = fixture.wait_request(index + 1)
                assert schemas(after) == definitions, name
                results[name] = tool_result(previous, after, index, name, args)
                previous = after
            tty.expect(ANSWER)
            tty.expect_idle()

            assert json.loads(results['memory_recall']) == RECALL_RESULT, results
            assert json.loads(results['memory_inspect']) == INSPECT_RESULT, results
            for receipt, call_args in ((RECALL_RECEIPT, RECALL_ARGS), (INSPECT_RECEIPT, INSPECT_ARGS)):
                assert json.loads((fixture.home / receipt).read_text(encoding='utf-8')) == call_args
            assert not (bundle / 'scripts' / '__pycache__').exists()
            assert results['read_file'] == f'1: {OLD}\n2: {OTHER}', results
            assert FILE in results['glob'], results
            grep = results['grep']
            assert FILE in grep and grep.count(OLD) == 1 and OTHER not in grep, grep
            assert results['edit_file'].startswith(f'Edited {(fixture.cwd / FILE).resolve()}: replaced '), results
            assert results['write_file'] == f'Created new file: {(fixture.cwd / OUTPUT).resolve()} (1 lines).', results
            assert results['shell'] == f'stdout:\n{SHELL_TEXT}\n\nexit_code: 0', results
            verify_note(NEW)
            assert (fixture.cwd / OUTPUT).read_text(encoding='utf-8') == OUTPUT_TEXT
            assert (fixture.cwd / SHELL_FILE).read_text(encoding='utf-8') == SHELL_TEXT

            tty.send(f'{FOLLOWUP}\r'.encode())
            followup = fixture.wait_request(len(STEPS) + 1)
            assert schemas(followup) == definitions
            assert followup['messages'] == initial['messages'] + [
                {'role': 'assistant', 'content': ANSWER}, {'role': 'user', 'content': FOLLOWUP},
            ], followup['messages']
            tty.expect(FOLLOWUP_ANSWER)
            tty.expect_idle()
            tty.send(b'/quit\r')
        assert len(fixture.requests) == len(STEPS) + 2


def legacy(binary, root):
    with OfflineChat(binary, root, rows=ROWS, cols=COLS) as fixture:
        install(fixture, root, old=True)
        fixture.reply(ANSWER)
        with fixture.launch(f'@{AGENT}') as tty:
            tty.frame = transcript = Transcript()
            tty.expect_idle()
            assert STARTUP_PROMPT not in transcript.visible_history()
            assert 'Session tools enabled:' not in transcript.visible_history()
            tty.send(f'{PROMPT}\r'.encode())
            tty.expect(ANSWER)
            tty.expect_idle()
            tty.send(b'/quit\r')
        request, = fixture.requests
        assert not request.get('tools'), request


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error('binary must be an absolute path')
    for check in (journey, legacy):
        with TemporaryDirectory(prefix='journey-') as temporary:
            check(args.binary, Path(temporary))
    print('OK: approved memory and workspace tools continued through real chat; legacy profile granted none')
