#!/usr/bin/env python3
"""Ask SSE tool guards: python3 -B tests/ask/test_stream_guard.py ./term-llm."""

import json

from ask_driver import Ask, tool


CANARY = 'stream-read-fixture-茶'
FILES = {'latency.csv': f'not selected\n{CANARY}\nalso not selected\n'}
READ_ARGS = {'path': 'latency.csv', 'start_line': 2, 'end_line': 2}
ANSWER = 'Finished the follow-up turn.'
ENABLE_READ = ['--porcelain', '--tools', 'read_file']


def read_turns():
    return [[tool('read-1', arguments=json.dumps(READ_ARGS))], [ANSWER]]


def advertised_tools(request):
    assert request.get('stream') is True, request
    return [entry['function']['name'] for entry in request.get('tools') or []]


def follow_up(s, call_id, name):
    assert len(s.requests) == 2, s.requests
    messages = s.requests[1]['messages']
    assert advertised_tools(s.requests[1]) == advertised_tools(s.requests[0]), s.requests[1]
    assert messages[-1] == {
        'role': 'user',
        'content': '<developer>\nIMPORTANT: Do not call any tools. Use the information already retrieved and answer directly.\n</developer>',
    }, messages
    messages = messages[:-1]
    assert [msg['role'] for msg in messages[-3:]] == ['user', 'assistant', 'tool'], messages
    calls = messages[-2]['tool_calls']
    assert len(calls) == 1, calls
    assert calls[0]['id'] == call_id and calls[0]['function']['name'] == name, calls
    assert messages[-1]['tool_call_id'] == call_id, messages[-1]
    return calls[0]['function']['arguments'], messages[-1]['content']


def main():
    # Even with tracing on, an unsolicited tool request must not be processed.
    with Ask(args=['--trace'], turns=read_turns(), files=FILES) as s:
        assert s.finish() > 0, s.stderr
        assert len(s.requests) == 1, s.requests
        assert advertised_tools(s.requests[0]) == []
        assert b'tools are disabled' in s.stderr.lower(), s.stderr
        assert not s.stdout and CANARY.encode() not in s.stderr, (s.stdout, s.stderr)
        assert b'tool_result' not in s.stderr, s.stderr

    # The same request may read the selected line after explicit opt-in.
    with Ask(args=[*ENABLE_READ, '--max-turns', '2'], turns=read_turns(), files=FILES) as s:
        assert s.finish() == 0, s.stderr
        assert advertised_tools(s.requests[0]) == ['manage_workspace', 'read_file']
        arguments, result = follow_up(s, 'read-1', 'read_file')
        assert json.loads(arguments) == READ_ARGS, arguments
        assert result == f'2: {CANARY}', result
        assert s.stdout == f'{ANSWER}\n\n'.encode() and not s.stderr, (s.stdout, s.stderr)

    # Lowering only the budget blocks the second request, not direct answers.
    with Ask(args=[*ENABLE_READ, '--max-turns', '1'], turns=read_turns(), files=FILES) as s:
        assert s.finish() > 0, s.stderr
        assert len(s.requests) == 1, s.requests
        assert b'max turns (1)' in s.stderr.lower(), s.stderr
        assert not s.stdout and CANARY.encode() not in s.stderr, (s.stdout, s.stderr)
    with Ask(args=[*ENABLE_READ, '--max-turns', '1'], turns=[[ANSWER]]) as s:
        assert s.finish() == 0, s.stderr
        assert len(s.requests) == 1 and s.stdout == f'{ANSWER}\n\n'.encode(), (s.requests, s.stdout)

    # Use an inert shell request with no command; it must be rejected as an
    # unregistered tool, not accepted and then rejected for bad arguments.
    turns = [[tool('shell-1', name='shell', arguments='{}')], [ANSWER]]
    with Ask(args=[*ENABLE_READ, '--max-turns', '2'], turns=turns) as s:
        assert s.finish() == 0, s.stderr
        assert advertised_tools(s.requests[0]) == ['manage_workspace', 'read_file']
        _, result = follow_up(s, 'shell-1', 'shell')
        assert 'tool not registered: shell' in result.lower(), result
        assert s.stdout == f'{ANSWER}\n\n'.encode() and not s.stderr, (s.stdout, s.stderr)

    # Reject the whole selection when one tool is unknown.
    with Ask(args=['--tools', 'read_file,unknown'], turns=[[ANSWER]]) as s:
        assert s.finish() > 0, s.stderr
        assert not s.requests and not s.stdout, (s.requests, s.stdout)
        assert b'--tools' in s.stderr, s.stderr

    print('OK: ask SSE tools are opt-in, scoped, and bounded by the turn limit')


if __name__ == '__main__':
    main()
