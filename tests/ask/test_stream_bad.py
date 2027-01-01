#!/usr/bin/env python3
"""Reject broken ask streams: python3 -B tests/ask/test_stream_bad.py ./term-llm."""

from ask_driver import Ask, tool


PARTIAL = 'Partial answer.'
CANARY = 'local-read-result-canary'
FILE = {'latency.csv': CANARY + '\n'}
ARGS = ['--text', '--tools', 'read_file', '--trace']
STOP = b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
DONE = b'data: [DONE]\n\n'


def check_control():
    # The identical tool delta must really read the fixture on a complete turn.
    with Ask(args=ARGS, files=FILE,
             turns=[[PARTIAL, tool(), STOP, DONE], ['Read finished.']]) as s:
        assert s.finish() == 0, (s.text, s.stderr)
        assert len(s.requests) == 2, s.requests
        result = s.requests[1]['messages'][-1]
        assert result['role'] == 'tool' and CANARY in result['content'], result
        assert CANARY.encode() in s.stderr, s.stderr  # --trace exposes execution.
        assert 'Read finished.' in s.text, s.text


def check_bad(name, framing, tail):
    with Ask(args=ARGS, files=FILE, framing=framing,
             turns=[[PARTIAL, tool(), *tail]]) as s:
        assert s.finish() > 0, (name, s.text, s.stderr)
        assert not s.stdout, (name, s.stdout)  # no uncommitted plain output
        assert s.stderr.strip(), (name, 'missing error diagnostic', s.text)
        assert len(s.requests) == 1, (name, s.requests)
        assert b'tool_result' not in s.stderr, (name, s.stderr)
        assert CANARY.encode() not in s.stdout + s.stderr, (name, s.text, s.stderr)


if __name__ == '__main__':
    check_control()
    # Explicit raw byte tails disable the driver's automatic stop/DONE frames.
    # A valid suffix must not mask an earlier malformed event.
    check_bad('malformed complete event', 'chunked', [b'data: {invalid}\n\n', STOP, DONE])
    # A completed finish_reason alone must not authorize a read when DONE is torn.
    check_bad('EOF inside terminal event', 'length', [STOP, b'data: [DONE]\n'])
    check_bad('EOF after finish without DONE', 'length', [STOP])
    # The last frame can be well formed while the conversation turn is incomplete.
    check_bad('EOF without a terminal event', 'close', [b': keepalive\n\n'])
    print('OK: malformed and truncated ask streams fail without committing plain output or executing tools')

# Plain answers are transactional even without tools. JSON can stream
# uncommitted text, but must include an explicit error and return nonzero.
if __name__ == '__main__':
    import json
    for args in [[], ['--json']]:
        with Ask(args=args, turns=[[PARTIAL, STOP]]) as s:
            assert s.finish() > 0, (args, s.text, s.stderr)
            if not args:
                assert not s.stdout and s.stderr
            else:
                events = [json.loads(x) for x in s.stdout.splitlines()]
                assert [e['type'] for e in events] == ['session.started', 'text.delta', 'error', 'stats', 'done'], events
                assert events[1]['text'] == PARTIAL
