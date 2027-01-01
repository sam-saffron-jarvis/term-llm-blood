#!/usr/bin/env python3
"""Ask must keep Responses reasoning summary deltas out of visible output."""

import json

from chatgpt_driver import GPT


VISIBLE_A = 'Public answer part one. '
VISIBLE_B = 'Public answer part two.'
VISIBLE = VISIBLE_A + VISIBLE_B
SUMMARY_A = 'SUMMARYONLYFIXTUREALPHA'
SUMMARY_B = 'SUMMARYONLYFIXTUREBETA'
SUMMARY_C = 'SUMMARYONLYFIXTURETRAILING'
MARKERS = (SUMMARY_A, SUMMARY_B, SUMMARY_C)

# summary_text is reasoning summary transport, not assistant text. Interleave it
# before, between and after output_text deltas; no private reasoning/encrypted
# notes are synthesized here.
events = [
    {'type': 'response.output_item.added', 'output_index': 1,
     'item': {'type': 'reasoning', 'id': 'rs_fixture', 'summary': []}},
    {'type': 'response.reasoning_summary_part.added', 'output_index': 1,
     'summary_index': 0, 'part': {'type': 'summary_text', 'text': ''}},
    {'type': 'response.reasoning_summary_text.delta', 'output_index': 1,
     'summary_index': 0, 'delta': SUMMARY_A},
    {'type': 'response.output_text.delta', 'output_index': 0,
     'content_index': 0, 'delta': VISIBLE_A},
    {'type': 'response.reasoning_summary_text.delta', 'output_index': 1,
     'summary_index': 0, 'delta': SUMMARY_B},
    {'type': 'response.output_text.delta', 'output_index': 0,
     'content_index': 0, 'delta': VISIBLE_B},
    {'type': 'response.output_text.done', 'output_index': 0,
     'content_index': 0, 'text': VISIBLE},
    {'type': 'response.reasoning_summary_text.delta', 'output_index': 1,
     'summary_index': 0, 'delta': SUMMARY_C},
    {'type': 'response.reasoning_summary_text.done', 'output_index': 1,
     'summary_index': 0, 'text': SUMMARY_A + SUMMARY_B + SUMMARY_C},
    {'type': 'response.reasoning_summary_part.done', 'output_index': 1,
     'summary_index': 0, 'part': {'type': 'summary_text', 'text': SUMMARY_A + SUMMARY_B + SUMMARY_C}},
    {'type': 'response.output_item.done', 'output_index': 1,
     'item': {'type': 'reasoning', 'id': 'rs_fixture', 'summary': []}},
    {'type': 'response.completed', 'response': {
        'id': 'resp_fixture', 'status': 'completed',
        'usage': {'input_tokens': 12, 'output_tokens': 5, 'total_tokens': 17,
                  'input_tokens_details': {'cached_tokens': 0},
                  'output_tokens_details': {'reasoning_tokens': 2}}}},
]


def assert_no_summary(result):
    for marker in MARKERS:
        assert marker.encode() not in result.stdout, (marker, result.stdout)
        assert marker.encode() not in result.stderr, (marker, result.stderr)


with GPT() as g:
    g.turns = [events]
    result = g.run('ask', '--porcelain', 'Give the public answer.')
    assert result.returncode == 0, result.stderr
    assert_no_summary(result)
    assert result.stdout.rstrip(b'\n') == VISIBLE.encode(), result.stdout
    assert len(g.requests) == 1, g.requests

with GPT() as g:
    g.turns = [events]
    result = g.run('ask', '--json', 'Give the public answer.')
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert_no_summary(result)
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert ''.join(row.get('text', '') for row in rows if row.get('type') == 'text.delta') == VISIBLE, rows
    assert rows[-1]['type'] == 'done', rows
    assert len(g.requests) == 1, g.requests

# A turn with only a summary delta has no visible assistant text.
summary_only = [
    {'type': 'response.reasoning_summary_text.delta', 'output_index': 1,
     'summary_index': 0, 'delta': SUMMARY_A},
    {'type': 'response.completed', 'response': {
        'id': 'resp_summary', 'status': 'completed',
        'usage': {'input_tokens': 3, 'output_tokens': 1, 'total_tokens': 4,
                  'output_tokens_details': {'reasoning_tokens': 1}}}},
]
with GPT() as g:
    g.turns = [summary_only]
    result = g.run('ask', '--porcelain', 'Think only.')
    assert result.returncode == 0, result.stderr
    assert_no_summary(result)
    assert result.stdout.strip() == b'', result.stdout

print('OK: ask keeps ChatGPT summary_text deltas separate from visible text')
