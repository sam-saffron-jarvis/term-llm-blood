#!/usr/bin/env python3
"""Run with python3 -B tests/providers/test_chatgpt_done.py ./term-llm.

A ChatGPT Responses stream may deliver a message only in the terminal
completed snapshot, with its text inside a content array of parts. A normal
stream repeats the same message after text deltas; that snapshot must not
duplicate output already shown.
"""

from chatgpt_driver import GPT


COMPLETED = 'COMPLETED FALLBACK'
DELTA = 'NORMAL DELTA ANSWER'


def completed_message(texts, item_id):
    return {
        'id': item_id,
        'type': 'message',
        'role': 'assistant',
        'status': 'completed',
        'content': [
            {'type': 'output_text', 'text': text, 'annotations': []}
            for text in texts
        ],
    }


def completed_event(response_id, items):
    return {
        'type': 'response.completed',
        'response': {
            'id': response_id,
            'status': 'completed',
            'output': items,
        },
    }


def completed_only_fallback():
    with GPT() as g:
        g.turns = [[
            completed_event(
                'resp_done_only',
                [completed_message(['COMPLETED ', 'FALLBACK'], 'msg_done')],
            ),
        ]]
        result = g.run('ask', 'Answer only in the completed response.')
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == (COMPLETED + '\n\n').encode(), (
            'completed response.output message content fallback',
            result.stdout, result.stderr)
        assert len(g.requests) == 1, g.requests


def normal_delta_no_duplicate():
    with GPT() as g:
        g.turns = [[
            {
                'type': 'response.output_text.delta',
                'item_id': 'msg_delta',
                'output_index': 0,
                'content_index': 0,
                'delta': DELTA,
            },
            completed_event(
                'resp_delta',
                [completed_message([DELTA], 'msg_delta')],
            ),
        ]]
        result = g.run('ask', 'Answer with a normal streamed delta.')
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == (DELTA + '\n\n').encode(), (
            'completed snapshot duplicated the streamed delta',
            result.stdout, result.stderr)
        assert len(g.requests) == 1, g.requests


if __name__ == '__main__':
    completed_only_fallback()
    normal_delta_no_duplicate()
    print('OK: completed-only response.output fallback prints once and deltas are not duplicated')
