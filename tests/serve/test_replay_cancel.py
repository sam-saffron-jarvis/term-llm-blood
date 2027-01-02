"""Check that a web disconnect detaches, while Stop closes the upstream."""

from contextlib import ExitStack, contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time


BASE = '/rejoin'
RESPONSES = '/v1/responses'
SEED = 'remember this synthetic turn'
STOPPED = 'cancel this synthetic turn'
NEXT = 'complete this synthetic turn'
SEED_TEXT = 'saved answer'
PARTIAL = 'stoppable partial'
NEXT_TEXT = 'next answer'
NEXT_TAIL = ' finished'
TIMEOUT = 6
TERMINAL = {'response.cancelled', 'response.completed', 'response.failed'}


class Gate:
    def __init__(self):
        self.ready = Event()
        self.release = Event()
        self.peer = None

    def assert_open(self):
        assert self.ready.wait(TIMEOUT), 'provider did not reach the gate'
        assert not self.release.is_set(), 'provider tail has already been released'
        assert not select.select([self.peer], [], [], 0)[0], 'provider peer closed early'

    def assert_closed(self):
        assert not self.release.is_set(), 'cannot attribute peer closure after fixture release'
        assert select.select([self.peer], [], [], TIMEOUT)[0], 'Stop did not close provider peer'
        try:
            assert self.peer.recv(1) == b'', 'unexpected bytes from the provider client'
        except ConnectionResetError:
            pass  # Reset is also proof that the upstream transfer was closed.


def chunk(text):
    choice = {'index': 0, 'delta': {'content': text} if text is not None else {},
              'finish_reason': 'stop' if text is None else None}
    event = {'id': 'fixture-replay-stop', 'object': 'chat.completion.chunk',
             'created': 1, 'model': 'tiny', 'choices': [choice]}
    return ('data: ' + json.dumps(event) + '\n\n').encode()


@contextmanager
def provider(stopped, following, calls):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path != '/v1/models':
                self.send_error(404)
                return
            data = b'{"object":"list","data":[{"id":"tiny","object":"model"}]}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.path != '/v1/chat/completions':
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            messages = [(m['role'], m['content']) for m in body['messages'] if m['role'] != 'system']
            calls.append(messages)
            last = messages[-1]
            if last == ('user', SEED):
                head, tail, gate = chunk(SEED_TEXT), b'', None
            elif last == ('user', STOPPED):
                head, tail, gate = chunk(PARTIAL), chunk(' never committed'), stopped
            elif last == ('user', NEXT):
                head, tail, gate = chunk(NEXT_TEXT), chunk(NEXT_TAIL), following
            else:
                self.send_error(400)
                return
            tail += chunk(None) + b'data: [DONE]\n\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(head) + len(tail)))
            self.end_headers()
            self.wfile.write(head)
            self.wfile.flush()
            if gate:
                gate.peer = self.connection
                gate.ready.set()
                if not gate.release.wait(4 * TIMEOUT) or gate is stopped:
                    return
            self.wfile.write(tail)
            self.wfile.flush()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            stopped.release.set()
            following.release.set()
            server.shutdown()
            thread.join(TIMEOUT)


@contextmanager
def serve(binary, upstream):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = root / 'config' / 'term-llm' / 'config.yaml'
        config.parent.mkdir(parents=True)
        config.write_text(
            'serve:\n  projects:\n    enabled: false\n'
            'default_provider: ollama\nproviders:\n  ollama:\n'
            '    type: openai_compatible\n    model: tiny\n'
            f'    base_url: http://127.0.0.1:{upstream}/v1\n', encoding='utf-8',
        )
        env = {'HOME': tmp, 'TMPDIR': tmp, 'PATH': '/usr/local/bin:/usr/bin:/bin',
               'TERM': 'dumb', 'LC_ALL': 'C.UTF-8', 'TERM_LLM_SKIP_UPDATE_CHECK': '1',
               **{f'XDG_{name.upper()}_HOME': str(root / name)
                  for name in ('config', 'data', 'cache', 'state')}}
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        with subprocess.Popen([binary, 'serve', 'web', '--no-auth', '--base-path', BASE,
                               '--port', str(port)], cwd=tmp, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                deadline = time.monotonic() + TIMEOUT
                while True:
                    assert proc.poll() is None, ('serve exited', proc.returncode)
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                            break
                    except OSError:
                        assert time.monotonic() < deadline, 'serve did not start'
                        time.sleep(0.02)  # Readiness only; the scenario uses gates.
                yield port
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)


@contextmanager
def request(port, method, path, *, sid='', payload=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=TIMEOUT)
    try:
        headers = {'X-Term-LLM-UI-Version': 'fixture-replay-stop'}
        if sid:
            headers['X-Term-LLM-Session-ID'] = sid
        if payload is not None:
            headers['Content-Type'] = 'application/json'
        conn.request(method, BASE + path, None if payload is None else json.dumps(payload), headers)
        with conn.getresponse() as response:
            assert response.status == 200, (method, path, response.status)
            yield conn, response
    finally:
        conn.close()


def answer(port, text, client_id, *, sid='', previous=''):
    payload = {'stream': True, 'agent': '', 'no_project': True, 'client_message_id': client_id,
               'input': [{'type': 'message', 'role': 'user', 'content': text,
                          'client_message_id': client_id}]}
    if previous:
        payload['previous_response_id'] = previous
    return request(port, 'POST', RESPONSES, sid=sid, payload=payload)


def metadata(port, path, *, sid, method='GET', payload=None):
    with request(port, method, path, sid=sid, payload=payload) as (_, response):
        return json.load(response)


def events(response):
    assert response.headers.get_content_type() == 'text/event-stream'
    while line := response.readline(65536):
        if not line.startswith(b'data: '):
            continue
        assert line.endswith(b'\n'), 'truncated SSE data line'
        data = line[6:].strip()
        yield '[DONE]' if data == b'[DONE]' else json.loads(data)


def first_delta(stream, expected):
    for event in stream:
        assert isinstance(event, dict) and event['type'] not in TERMINAL, event
        if event['type'] == 'response.output_text.delta':
            assert event['delta'] == expected, event
            return event['sequence_number']
    raise AssertionError('no delta before EOF')


def end_events(stream, kind):
    items = list(stream)
    assert items and items[-1] == '[DONE]' and items.count('[DONE]') == 1, items
    terminal, = [item for item in items[:-1] if item['type'] in TERMINAL]
    assert terminal['type'] == kind and terminal is items[-2], items
    return items[:-1]


def check(binary):
    stopped, following, calls = Gate(), Gate(), []
    with provider(stopped, following, calls) as upstream, serve(binary, upstream) as port:
        with answer(port, SEED, 'stop-seed') as (_, response):
            sid, seed = response.headers['X-Session-ID'], response.headers['X-Response-ID']
            assert sid and seed
            end_events(events(response), 'response.completed')
        session = f'/v1/sessions/{sid}/state'
        before = metadata(port, session, sid=sid)
        assert before['lastResponseId'] == seed and before['transcript_rev'] == 2, before

        with answer(port, STOPPED, 'stop-cancel', sid=sid, previous=seed) as (conn, response):
            rid = response.headers['X-Response-ID']
            assert rid and rid != seed and response.headers['X-Session-ID'] == sid
            cursor = first_delta(events(response), PARTIAL)
            if conn.sock is not None:
                conn.sock.shutdown(socket.SHUT_RDWR)
        run = f'{RESPONSES}/{rid}'
        active = metadata(port, run, sid=sid)
        assert active['id'] == rid and active['status'] == 'in_progress', active
        assert active['last_sequence_number'] >= cursor, active
        stopped.assert_open()

        with request(port, 'GET', f'{run}/events?after={cursor}', sid=sid) as (_, response):
            assert response.headers['X-Term-LLM-Response-Status'] == 'in_progress'
            stopped.assert_open()
            reply = metadata(port, run + '/cancel', sid=sid, method='POST', payload={})
            assert reply['id'] == rid and reply['object'] == 'response.cancel', reply
            assert reply['status'] == 'cancelling' and reply['replayed'] is False, reply
            stopped.assert_closed()  # Stop, not the test fixture, must close the transfer.
            cancelled = end_events(events(response), 'response.cancelled')
            assert all(item['sequence_number'] > cursor for item in cancelled), cancelled
            terminal = cancelled[-1]['response']
            assert terminal['id'] == rid and terminal['status'] == 'cancelled', terminal
        stopped.release.set()
        state = metadata(port, run, sid=sid)
        assert state['id'] == rid and state['status'] == 'cancelled', state
        assert state['last_sequence_number'] == cancelled[-1]['sequence_number'], state
        idle = metadata(port, session, sid=sid)
        assert idle['active_run'] is False and idle['lastResponseId'].startswith('resp_msg_'), idle
        assert idle['transcript_rev'] == before['transcript_rev'] + 1, idle
        repeated = metadata(port, run + '/cancel', sid=sid, method='POST')
        assert repeated['id'] == rid and repeated['status'] == 'cancelled', repeated
        assert repeated['replayed'] is True, repeated

        with answer(port, NEXT, 'stop-next', sid=sid, previous=idle['lastResponseId']) as (_, response):
            new_rid = response.headers['X-Response-ID']
            assert new_rid and new_rid not in (seed, rid) and response.headers['X-Session-ID'] == sid
            stream = events(response)
            first_delta(stream, NEXT_TEXT)
            following.assert_open()
            stale = metadata(port, run + '/cancel', sid=sid, method='POST', payload={})
            assert stale['id'] == rid and stale['status'] == 'cancelled', stale
            assert stale['replayed'] is True, stale
            new = metadata(port, f'{RESPONSES}/{new_rid}', sid=sid)
            assert new['id'] == new_rid and new['status'] == 'in_progress', new
            following.assert_open()
            following.release.set()
            completed = end_events(stream, 'response.completed')
            assert ''.join(item['delta'] for item in completed
                           if item['type'] == 'response.output_text.delta') == NEXT_TAIL, completed
        final = metadata(port, session, sid=sid)
        assert final['active_run'] is False and final['lastResponseId'] == new_rid, final
        assert final['transcript_rev'] == before['transcript_rev'] + 3, final
        seed_history = [('user', SEED), ('assistant', SEED_TEXT)]
        assert calls == [[('user', SEED)], seed_history + [('user', STOPPED)],
                         seed_history + [('user', STOPPED), ('user', NEXT)]], calls


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/blood-executable')
    check(sys.argv[1])
