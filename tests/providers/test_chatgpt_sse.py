#!/usr/bin/env python3
"""Raw ChatGPT SSE framing: python3 -B tests/providers/test_chatgpt_sse.py ./term-llm.

g.raw carries one CRLF-framed SSE body with comments, multi-line data fields,
and response text split across several events (including multibyte UTF-8).
The user must see exactly the concatenated response, once.
"""

import json

from chatgpt_driver import GPT


# UTF-8 text split across event boundaries, including inside words/characters
# of multi-byte scripts so concatenation must preserve bytes exactly.
PARTS = ['Crème ', 'brûl', 'ée ', '🌊', '世界 ', '✓']
ANSWER = ''.join(PARTS)


def text_event(part):
    # UTF-8 JSON split over two SSE data lines joined with LF by the receiver;
    # comments appear before and inside the event, and lines end with CRLF.
    return (
        b': keepalive comment\r\n'
        b'event: response.output_text.delta\r\n'
        b': comment inside event\r\n'
        b'data: {"type":"response.output_text.delta",\r\n'
        b'data: "output_index":0,"content_index":0,"item_id":"msg_sse","delta":"'
        + part.encode('utf-8') +
        b'"}\r\n'
        b'\r\n'
    )


# Include the final full output text as well as the deltas: a completed
# response must not duplicate text the user already saw streamed.
completed = {
    'type': 'response.completed',
    'response': {
        'id': 'resp_sse',
        'status': 'completed',
        'output': [{
            'id': 'msg_sse',
            'type': 'message',
            'role': 'assistant',
            'status': 'completed',
            'content': [{'type': 'output_text', 'text': ANSWER, 'annotations': []}],
        }],
    },
}
RAW_SSE = (
    b': leading comment\r\n\r\n'
    + b''.join(text_event(part) for part in PARTS)
    + b'event: response.completed\r\n'
      b'data: ' + json.dumps(completed, ensure_ascii=False).encode('utf-8') + b'\r\n\r\n'
    + b': trailing comment\r\n\r\n'
)
EXPECTED = ANSWER.encode('utf-8')


with GPT() as g:
    g.raw = RAW_SSE
    result = g.run('ask', 'Stream a split UTF-8 reply.')
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stdout == EXPECTED + b'\n\n', ('exact response', result.stdout)
    assert result.stderr == b'', result.stderr
    assert len(g.requests) == 1, g.requests
    request = g.requests[0]
    assert request.get('stream') is True and request.get('store') is False, request

# The JSON event stream exposes the same exact text, with no duplicated final.
with GPT() as g:
    g.raw = RAW_SSE
    result = g.run('ask', '--json', 'Stream a split UTF-8 reply.')
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == b'', result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    deltas = ''.join(e.get('text', '') for e in events if e['type'] == 'text.delta')
    assert deltas == ANSWER, ('joined deltas', deltas)
    assert not any(e['type'] == 'error' for e in events), events
    assert len(g.requests) == 1, g.requests

print('OK: CRLF/commented/multi-line ChatGPT SSE with split UTF-8 yields exact response once')
