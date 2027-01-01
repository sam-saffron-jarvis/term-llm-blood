"""An abandoned Chat Completions stream must not strand the API listener."""

from contextlib import closing
import json
from pathlib import Path
import socket
import sys
from threading import Event
import time

from completions_fixture import Scenario


COMPLETIONS = '/audit/v1/chat/completions'
INTERRUPTED = 'synthetic interrupted request'
FRESH = 'synthetic fresh request'
FIRST = 'visible before disconnect'
RECOVERY = 'served by a new inference'


def chunk(delta, finish=None):
    event = {
        'id': 'fixture-disconnect',
        'object': 'chat.completion.chunk',
        'created': 1,
        'model': 'tiny',
        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}],
    }
    return ('data: ' + json.dumps(event) + '\n\n').encode('utf-8')


def payload(prompt, stream=False):
    return {'model': 'tiny', 'stream': stream,
            'messages': [{'role': 'user', 'content': prompt}]}


def wait_for_dispatch(app):
    # Poll only metadata, not inference: a transient busy status while the old
    # transfer unwinds must not lead to retrying either completion request.
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        status, _, body = app.request('GET', '/audit/v1/models')
        if status == 200:
            assert any(model['id'] == 'tiny' for model in json.loads(body)['data'])
            return
        assert status in (409, 503), ('unexpected metadata status after disconnect', status)
        time.sleep(0.05)
    raise AssertionError('listener remained busy after the upstream tail was released')


def check(binary):
    release = Event()
    tail_attempted = Event()
    head = chunk({'role': 'assistant', 'content': FIRST})
    terminal = chunk({}, 'stop') + b'data: [DONE]\n\n'
    tail = chunk({'content': 'discarded tail'}) + terminal

    def respond(handler, body):
        interrupted = body['messages'] == payload(INTERRUPTED)['messages']
        if interrupted:
            first, rest = head, tail
        else:
            assert body['messages'] == payload(FRESH)['messages'], 'unexpected upstream prompt'
            first, rest = chunk({'role': 'assistant', 'content': RECOVERY}), terminal
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Content-Length', str(len(first) + len(rest)))
        handler.end_headers()
        handler.wfile.write(first)
        handler.wfile.flush()
        if interrupted and not release.wait(timeout=8):
            return
        try:
            handler.wfile.write(rest)
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            if not interrupted:
                raise
        finally:
            if interrupted:
                tail_attempted.set()

    with Scenario(binary, respond=respond) as app:
        try:
            conn, response = app.open('POST', COMPLETIONS, payload(INTERRUPTED, stream=True))
            with closing(conn), closing(response):
                assert response.status == 200, response.status
                assert response.headers.get_content_type() == 'text/event-stream'
                line = response.readline(4096)
                assert line.startswith(b'data: ') and line.endswith(b'\n'), line
                assert response.readline(4096) == b'\n', 'incomplete first SSE frame'
                choice, = json.loads(line[6:])['choices']
                content = choice['delta']['content']
                assert content and FIRST.startswith(content), 'expected initial upstream text'
                assert not tail_attempted.is_set(), 'received output after fixture tail release'
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)
        finally:
            # Close both HTTP handles before waking upstream, even on failure.
            release.set()
        assert tail_attempted.wait(timeout=3), 'fixture did not attempt the released tail'

        wait_for_dispatch(app)
        status, _, body = app.request('POST', COMPLETIONS, payload(FRESH))
        assert status == 200, status
        choice, = json.loads(body)['choices']
        assert choice['message'] == {'role': 'assistant', 'content': RECOVERY}
        assert choice['finish_reason'] == 'stop'
        assert [post['messages'] for post in app.posts] == [
            payload(INTERRUPTED)['messages'], payload(FRESH)['messages'],
        ], 'expected one upstream call per prompt without a replay'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/blood-executable')
    check(sys.argv[1])
