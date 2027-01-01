#!/usr/bin/env python3
"""Failed events and cut-off ChatGPT streams fail cleanly, once, without leaks:
python3 -B tests/providers/test_chatgpt_cutoff.py ./term-llm."""

from chatgpt_driver import GPT


PROMPT = 'Give me a one line answer.'
PARTIAL = 'PARTIAL-CUTOFF-TEXT'
CANARY = 'BLOOD-GPT-ERROR-CANARY'
WORDS = (b'error', b'fail', b'incomplete', b'truncated', b'complete', b'stream')


def check(result, g, label):
    assert result.returncode > 0, (label, result.returncode, result.stdout, result.stderr)
    assert len(g.requests) == 1, (label, 'turn retried', g.requests)
    assert g.requests[0].get('stream') is True, (label, g.requests[0])
    assert g.gets == 1, (label, 'unexpected discovery retry', g.gets)
    # Plain ask is transactional: a cut-off turn commits no partial answer.
    assert result.stdout == b'', (label, 'partial output committed', result.stdout)
    assert result.stderr.strip(), (label, 'missing error diagnostic')
    low = result.stderr.lower()
    assert any(word in low for word in WORDS), (label, result.stderr)
    output = result.stdout + result.stderr
    assert CANARY.encode() not in output, (label, 'provider message leaked', output)
    assert g.token.encode() not in output, (label, 'proxy token leaked', output)
    assert PARTIAL.encode() not in output, (label, 'partial text leaked', output)


def failed_event():
    with GPT() as g:
        g.turns = [[
            {'type': 'response.created',
             'response': {'id': 'resp_cut', 'status': 'in_progress'}},
            {'type': 'response.output_text.delta', 'delta': PARTIAL},
            {'type': 'response.failed',
             'response': {'id': 'resp_cut', 'status': 'failed',
                          'error': {'code': 'server_error', 'message': CANARY}}},
        ]]
        check(g.run('ask', PROMPT), g, 'response.failed')


def truncated_events():
    with GPT() as g:
        g.turns = [[
            {'type': 'response.created',
             'response': {'id': 'resp_cut', 'status': 'in_progress'}},
            {'type': 'response.output_text.delta', 'delta': PARTIAL},
        ]]
        check(g.run('ask', PROMPT), g, 'EOF before response.completed')


def truncated_frame():
    with GPT() as g:
        # The final SSE data record is cut off mid-JSON and never terminated.
        g.raw = (
            b'event: response.created\ndata: {"type":"response.created",'
            b'"response":{"id":"resp_cut","status":"in_progress"}}\n\n'
            b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"'
            + PARTIAL.encode() + b'",'
        )
        check(g.run('ask', PROMPT), g, 'EOF inside SSE record')


if __name__ == '__main__':
    failed_event()
    truncated_events()
    truncated_frame()
    print('OK: ChatGPT failed events and truncated streams fail without retry, output or leaks')
