"""Require stateless Chat Completions SSE to deliver text before upstream EOF."""

from contextlib import closing
import json
import sys
from threading import Event

from completions_fixture import Scenario


FIRST = '雪 "first" \\\n'
TAIL = 'tail 🌊 cafe\u0301\tend'
PROMPT = 'synthetic gated streaming prompt'
DONE = b'[DONE]'


def upstream_chunk(delta, finish=None):
    chunk = {
        'id': 'fixture-stream-id',
        'object': 'chat.completion.chunk',
        'created': 1,
        'model': 'tiny',
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }
    return ('data: ' + json.dumps(chunk, ensure_ascii=False) + '\n\n').encode('utf-8')


def read_data(response):
    line = response.readline(4096)
    assert line.startswith(b'data: ') and line.endswith(b'\n'), 'expected an SSE data line'
    assert response.readline(4096) == b'\n', 'expected a complete SSE frame'
    return line[6:-1]


def verify_stream(response, release):
    assert response.status == 200, response.status
    assert response.headers.get_content_type() == 'text/event-stream'
    metadata = None
    text = bytearray()
    stopped = False
    for _ in range(64):
        data = read_data(response)
        if data == DONE:
            assert stopped, '[DONE] must follow the stop chunk'
            assert response.readline(4096) == b'', 'unexpected bytes after [DONE]'
            break
        assert not stopped, 'expected [DONE] immediately after stop'
        chunk = json.loads(data.decode('utf-8'))
        assert chunk['object'] == 'chat.completion.chunk'
        current = (chunk['id'], chunk['created'], chunk['model'])
        assert isinstance(current[0], str) and current[0]
        assert current[0] != 'fixture-stream-id'
        assert type(current[1]) is int and current[1] > 0
        assert current[2] == 'tiny'
        first = metadata is None
        if first:
            metadata = current
        else:
            assert current == metadata, 'completion metadata changed across frames'
        choice, = chunk['choices']
        assert choice['index'] == 0
        delta = choice['delta']
        finish = choice['finish_reason']
        if finish == 'stop':
            assert not first and delta == {}, 'stop must have an empty delta'
            stopped = True
            continue
        assert finish is None
        content = delta['content']
        assert isinstance(content, str) and content, 'expected a nonempty text delta'
        text.extend(content.encode('utf-8'))
        if first:
            assert delta['role'] == 'assistant'
            assert FIRST.encode('utf-8').startswith(text), 'first delta was not from the initial upstream frame'
            # Only a parsed downstream text event can unlock the remaining upstream bytes.
            release.set()
        else:
            assert 'role' not in delta
    else:
        raise AssertionError('missing terminal [DONE] within the frame limit')
    assert text == (FIRST + TAIL).encode('utf-8'), 'text was altered, dropped, or duplicated'


def check(binary):
    release = Event()
    head = upstream_chunk({'role': 'assistant', 'content': FIRST})
    tail = upstream_chunk({'content': TAIL}) + upstream_chunk({}, 'stop') + b'data: [DONE]\n\n'

    def respond(handler, _body):
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Content-Length', str(len(head) + len(tail)))
        handler.end_headers()
        handler.wfile.write(head)
        handler.wfile.flush()
        if release.wait(timeout=6):
            handler.wfile.write(tail)
            handler.wfile.flush()

    messages = [{'role': 'user', 'content': PROMPT}]
    payload = {'model': 'tiny', 'stream': True, 'messages': messages}
    with Scenario(binary, respond=respond) as app:
        # Release before scenario shutdown even if request opening or parsing fails.
        try:
            conn, response = app.open('POST', '/audit/v1/chat/completions', payload)
            with closing(conn), closing(response):
                verify_stream(response, release)
        finally:
            release.set()
        assert len(app.posts) == 1, 'expected exactly one upstream inference request'
        request = app.posts[0]
        assert request['model'] == 'tiny' and request['stream'] is True
        assert request['messages'] == messages


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/blood-executable')
    check(sys.argv[1])
