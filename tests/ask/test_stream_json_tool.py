#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_stream_json_tool.py ./term-llm."""

import json
import re

from ask_driver import Ask, tool


PATH = 'latency.csv'
CALL_ID = 'call_read_latency'
ARGS = {'path': PATH}
FILE = 'fixture-only-茶\nTokyo,113'
PREAMBLE = 'Checking the file.\n'
ANSWER = 'Read attempt complete.\n**See results.**'
TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z')


def check_read(files, success):
    with Ask(
        args=['--json', '--tools', 'read_file', '--max-turns', '3', '--yolo'],
        files=files,
        turns=[[PREAMBLE, tool(id=CALL_ID, arguments=json.dumps(ARGS))], [ANSWER]],
    ) as s:
        assert s.finish() == 0, (s.stdout, s.stderr, s.requests)
        assert s.stderr == b'', s.stderr
        assert s.stdout.endswith(b'\n'), s.stdout
        events = [json.loads(line) for line in s.stdout[:-1].decode('utf-8').split('\n')]
        assert [event['type'] for event in events] == [
            'session.started', 'text.delta', 'tool.started', 'tool.completed',
            'text.delta', 'stats', 'done',
        ], events
        for seq, event in enumerate(events):
            assert type(event['seq']) is int and event['seq'] == seq, event
            assert TIMESTAMP.fullmatch(event['ts']), event

        session, preamble, started, completed, answer, stats, _done = events
        assert session['tools'] == 'read_file', session
        assert preamble['text'] == PREAMBLE and answer['text'] == ANSWER, events
        # Go's JSONL completion record carries the preview, never the result body.
        identity = {'call_id': CALL_ID, 'name': 'read_file', 'info': f'({PATH})'}
        assert without_envelope(started) == dict(identity, args=ARGS), started
        assert without_envelope(completed) == dict(identity, success=success), completed
        assert completed['success'] is success, completed
        assert stats['tool_calls'] == 1 and stats['llm_calls'] == 2, stats

        assert len(s.requests) == 2, s.requests
        initial, followup = s.requests
        assert initial['stream'] is True and followup['stream'] is True, s.requests
        assert [entry['function']['name'] for entry in initial['tools']] == ['read_file'], initial
        messages = followup['messages']
        assert messages[:-2] == initial['messages'], messages
        assistant, result = messages[-2:]
        assert [assistant['role'], result['role']] == ['assistant', 'tool'], messages
        call, = assistant['tool_calls']
        assert call['id'] == result['tool_call_id'] == CALL_ID, messages
        assert call['function']['name'] == 'read_file', call
        assert json.loads(call['function']['arguments']) == ARGS, call
        if success:
            assert result['content'] == '1: fixture-only-茶\n2: Tokyo,113', result
        else:
            assert result['content'].startswith('Error [FILE_NOT_FOUND]:'), result


def without_envelope(event):
    return {key: value for key, value in event.items() if key not in ('seq', 'ts', 'type')}


# Same call and final response in both fixtures; only safe local file presence
# changes. The provider replay, not the canned final answer, proves execution.
check_read({PATH: FILE}, success=True)
check_read({}, success=False)
print('OK: Go-compatible JSONL tool lifecycle and real read_file replay')
