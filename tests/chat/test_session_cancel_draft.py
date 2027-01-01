#!/usr/bin/env python3
"""Cancel a stalled chat stream after typing ahead:
python3 -B tests/chat/test_session_cancel_draft.py ./term-llm.

A loopback SSE provider sends only a partial reply, then holds the stream open
on a fixture gate. While the gate is held, the user types the next prompt.
Cancelling must close the provider transport and return to idle without a
retry; the typed draft stays in the composer and Enter submits it exactly
once. Neither the cancelled prompt nor the partial reply may reach the next
wire request or completed session storage.
"""

import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time


STALL_PROMPT = "Start the reply that stalls after a partial chunk"
PARTIAL = "PARTIAL-CANCEL-DRAFT-REPLY"
AHEAD_DRAFT = "typed-ahead draft kept across cancel"
DRAFT_REPLY = "COMPLETED-DRAFT-ANSWER"
SYSTEM_PROMPT = "You are a helpful assistant."
FORBIDDEN = (STALL_PROMPT, PARTIAL, "Cancelled")
TIMEOUT = 8
ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{16}\b")
DEC_MODE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")

# Strip terminal controls, treating absolute row positioning as a row boundary
# because chat paints rows with CUP rather than writing LF to the terminal.
_ESCAPE = re.compile(
    r'(?P<row>(?:\x1b\[|\x9b)[0-9;]*[Hf])'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*(?:[@-~]|$)'
    r'|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)'
    r'|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|$)'
    r'|\x1b[ -/]*(?:[0-~]|$)'
    r'|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)
_ALT_SCREEN = b'\x1b[?1049h'


def _visible(raw):
    return _ESCAPE.sub(lambda match: '\n' if match.group('row') else '',
                       raw.decode('utf-8', errors='replace'))


def _delta(text):
    return {'choices': [dict(index=0, delta={'content': text}, finish_reason=None)]}


def _sse(payload):
    return ('data: ' + json.dumps(payload, ensure_ascii=False) + '\n\n').encode('utf-8')


def _write_chunk(handler, packet):
    handler.wfile.write(f'{len(packet):x}\r\n'.encode('ascii') + packet + b'\r\n')
    handler.wfile.flush()


def _last_user_content(body):
    messages = body.get('messages') if isinstance(body, dict) else None
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if isinstance(message, dict) and message.get('role') == 'user':
            return message.get('content')
    return None


class CancelDraftFixture:
    """A disposable config, workspace, DB and loopback streaming provider."""

    def __init__(self, binary):
        self.binary = Path(binary).resolve(strict=True)
        self.requests = []
        self.draft_answered = 0
        self._lock = threading.Condition()
        self.stall_entered = threading.Event()
        self.stall_closed = threading.Event()
        self.release = threading.Event()
        self._tmp = None
        self.server = None
        self.thread = None
        self.root = self.cwd = self.db = None
        self.env = None

    def __enter__(self):
        owner = self

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            timeout = 5

            def log_message(self, *_):
                pass

            def do_POST(self):
                self.close_connection = True
                if self.path != '/v1/chat/completions':
                    try:
                        self.send_error(404)
                    except OSError:
                        pass
                    return
                try:
                    length = int(self.headers.get('Content-Length', '-1'))
                    if length < 0:
                        raise ValueError('negative length')
                    body = json.loads(self.rfile.read(length))
                except (TypeError, ValueError):
                    try:
                        self.send_error(400)
                    except OSError:
                        pass
                    return
                with owner._lock:
                    index = len(owner.requests)
                    owner.requests.append(body)
                    owner._lock.notify_all()
                if index == 0:
                    owner._stall_stream(self)
                    return
                if _last_user_content(body) == AHEAD_DRAFT:
                    with owner._lock:
                        accept = owner.draft_answered == 0
                        if accept:
                            owner.draft_answered += 1
                    if accept:
                        owner._complete_stream(self)
                        return
                try:
                    self.send_error(409)
                except OSError:
                    pass

        self._tmp = tempfile.TemporaryDirectory(prefix='cancel-draft-')
        self.root = Path(self._tmp.name)
        self.cwd = self.root
        self.db = self.root / 'sessions.db'
        self.server = Server(('127.0.0.1', 0), Handler)
        config = self.root / '.config' / 'term-llm'
        config.mkdir(parents=True)
        (config / 'config.yaml').write_text(
            'default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
            f'    model: fixture\n    base_url: http://127.0.0.1:{self.server.server_port}/v1\n',
            encoding='utf-8')
        self.env = {
            'PATH': '/usr/bin:/bin',
            'TERM': 'xterm-256color',
            'COLORTERM': 'truecolor',
            'HOME': str(self.root),
            'XDG_CONFIG_HOME': str(config.parent),
            'XDG_DATA_HOME': str(self.root),
            'XDG_CACHE_HOME': str(self.root),
            'XDG_STATE_HOME': str(self.root),
            'LC_ALL': 'C.UTF-8',
            'SHELL': '/bin/sh',
            'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        }
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       args=(.02,), daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.release.set()
        try:
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
            if self.thread is not None and self.thread.ident is not None:
                self.thread.join()
        finally:
            if self._tmp is not None:
                self._tmp.cleanup()

    def _stall_stream(self, handler):
        packet = _sse(_delta(PARTIAL))
        try:
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.send_header('Transfer-Encoding', 'chunked')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            _write_chunk(handler, packet)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            self.stall_closed.set()
            return
        self.stall_entered.set()
        # Event gate: hold the SSE stream open without finish or [DONE] until
        # the client aborts this connection (cancellation) or teardown releases
        # the handler. Never use a wall-clock sleep to infer cancellation.
        while not self.release.is_set():
            try:
                readable = select.select([handler.connection], [], [], 0.05)[0]
            except (OSError, ValueError):
                self.stall_closed.set()
                return
            if not readable:
                continue
            try:
                peek = handler.connection.recv(1, socket.MSG_PEEK)
            except OSError:
                self.stall_closed.set()
                return
            if not peek:
                self.stall_closed.set()
                return
            # Drain unexpected client bytes so select cannot spin.
            try:
                handler.connection.recv(1)
            except OSError:
                self.stall_closed.set()
                return

    def _complete_stream(self, handler):
        packets = [
            _sse(_delta(DRAFT_REPLY)),
            _sse({'choices': [dict(index=0, delta={}, finish_reason='stop')]})
            + b'data: [DONE]\n\n',
        ]
        try:
            handler.send_response(200)
            handler.send_header('Content-Type', 'text/event-stream')
            handler.send_header('Transfer-Encoding', 'chunked')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            for packet in packets:
                _write_chunk(handler, packet)
            handler.wfile.write(b'0\r\n\r\n')
            handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def wait_request(self, index, timeout=TIMEOUT):
        deadline = time.monotonic() + timeout
        with self._lock:
            while len(self.requests) <= index:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(
                        ('provider request timed out', index, len(self.requests)))
                self._lock.wait(remaining)
            return self.requests[index]

    def launch(self):
        return ChatPty(self.binary, self.cwd, self.env, self.db)


class ChatPty:
    """One real interactive chat process on a private PTY."""

    def __init__(self, binary, cwd, env, db, rows=24, cols=80):
        self._binary = binary
        self._cwd = cwd
        self._env = env
        self._db = db
        self._size = cols, rows
        self.pid = self.fd = None
        self.code = None
        self.raw = b''
        self._eof = False
        self._offset = 0

    def __enter__(self):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(self._cwd)
                self._set_size(0, *self._size)
                # The draft/storage journey does not exercise web search.
                # Pinned Go enables it in fresh, unprofiled chat by default.
                argv = [str(self._binary), 'chat', '--no-search', '--session-db', str(self._db)]
                os.execve(self._binary, argv, self._env)
            finally:
                os._exit(127)
        self._ready()
        return self

    def __exit__(self, *_):
        if self.pid and self.code is None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                os.waitpid(self.pid, 0)
            except ChildProcessError:
                pass
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    @staticmethod
    def _set_size(fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def _ready(self):
        deadline = time.monotonic() + 5
        while True:
            self.read(min(.025, max(0, deadline - time.monotonic())))
            _, entered, frame = self.raw.partition(_ALT_SCREEN)
            if entered and _visible(frame).strip():
                return
            if self._eof or time.monotonic() >= deadline:
                raise AssertionError(('no initial chat paint', self.text[-900:]))

    def send(self, data):
        pending = memoryview(data.encode() if isinstance(data, str) else data)
        while pending:
            pending = pending[os.write(self.fd, pending):]

    def read(self, dt):
        deadline = time.monotonic() + dt
        while self.fd is not None and not self._eof:
            if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            self.raw += data
            self._eof = not data
            if time.monotonic() >= deadline:
                break

    @property
    def text(self):
        self.read(0)
        return _visible(self.raw)

    def expect(self, text, timeout=TIMEOUT):
        deadline = time.monotonic() + timeout
        while True:
            history = self.text
            index = history.find(text, self._offset)
            if index >= 0:
                self._offset = index + len(text)
                return
            remaining = deadline - time.monotonic()
            if self._eof or remaining <= 0:
                raise AssertionError((text, history[-1200:]))
            self.read(min(.025, remaining))

    def finish(self, timeout=TIMEOUT):
        deadline = time.monotonic() + timeout
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(('chat still running', self.text[-900:]))
            if self._eof:
                time.sleep(min(.004, remaining))
            else:
                self.read(min(.025, remaining))
        self.read(.025)
        return self.code

    def quit(self, timeout=TIMEOUT):
        self.send('/quit\r')
        return self.finish(timeout)


def default_termios():
    # Chat has already painted when it returns, so use an untouched PTY.
    master, slave = pty.openpty()
    try:
        return termios.tcgetattr(slave)
    finally:
        os.close(slave)
        os.close(master)


def assert_restored(session, before, label):
    after = termios.tcgetattr(session.fd)
    assert after == before, (label, 'termios not restored', before, after)
    modes = [(params.split(b';'), action)
             for params, action in DEC_MODE.findall(session.raw)]
    for mode, entered, restored in ((b'1049', b'h', b'l'), (b'25', b'l', b'h'),
                                    (b'2004', b'h', b'l')):
        actions = [action for params, action in modes if mode in params]
        # Bracketed paste must be switched back off if chat enabled it.
        if mode == b'2004' and entered not in actions:
            continue
        assert entered in actions and actions[-1] == restored, (label, mode, actions)


def assert_request(request, prompt, label):
    assert request.get('stream') is True, (label, request)
    assert request.get('model') == 'fixture', (label, request)
    messages = request.get('messages')
    assert messages == [
        {'role': 'system', 'content': SYSTEM_PROMPT},
        {'role': 'user', 'content': prompt},
    ], (label, 'unexpected wire history', messages)


def run_cli(fixture, *args):
    proc = subprocess.run(
        [str(fixture.binary), *args],
        cwd=str(fixture.cwd),
        env=fixture.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10,
    )
    assert proc.returncode == 0, (args, proc.returncode, proc.stderr, proc.stdout)
    assert proc.stderr == b'', (args, proc.stderr)
    return proc.stdout.decode('utf-8')


def read_stored(fixture, label):
    db = fixture.db
    listing = run_cli(fixture, 'sessions', '--session-db', str(db), 'list')
    assert listing.endswith('\n'), (label, listing)
    ids = set(ID_RE.findall(listing))
    assert len(ids) == 1, (label, 'expected exactly one stored session', ids, listing)
    session_id = ids.pop()
    assert '#1' in listing, (label, listing)
    for token in ('chat', 'ollama', AHEAD_DRAFT):
        assert token in listing, (label, token, listing)
    for forbidden in FORBIDDEN:
        assert forbidden not in listing, (label, 'cancelled text in list', forbidden, listing)

    show_json = run_cli(fixture, 'sessions', '--session-db', str(db),
                        'show', '--json', session_id)
    data = json.loads(show_json)
    session = data['session']
    assert session['id'] == session_id, (label, session)
    assert session['number'] == 1, (label, session)
    assert session['mode'] == 'chat', (label, session)
    assert session['provider'] == 'ollama', (label, session)
    assert session['model'] == 'fixture', (label, session)
    assert session['user_turns'] == 1, (label, session)
    assert session['status'] == 'complete', (label, session)
    assert isinstance(session['created_at'], str) and session['created_at'], session
    assert isinstance(session['updated_at'], str) and session['updated_at'], session

    messages = data['messages']
    assert len(messages) == 2, (label, messages)
    for sequence, (role, text) in enumerate((('user', AHEAD_DRAFT),
                                             ('assistant', DRAFT_REPLY))):
        message = messages[sequence]
        assert message['role'] == role, (label, message)
        assert message['sequence'] == sequence, (label, message)
        assert message['turn_index'] == 1, (label, message)
        assert message['text_content'] == text, (label, message)
        assert message['parts'] == [], (label, message)
    for forbidden in FORBIDDEN:
        assert forbidden not in show_json, (label, 'cancelled text in show JSON', forbidden)

    raw = db.read_bytes()
    for forbidden in FORBIDDEN:
        assert forbidden.encode('utf-8') not in raw, (
            label, 'cancelled text in completed storage', forbidden)


def run_case(binary, label, key, before):
    with CancelDraftFixture(binary) as fixture:
        with fixture.launch() as session:
            session.expect('fixture\n')
            session.send(STALL_PROMPT + '\r')
            session.expect('Thinking')
            session.expect(PARTIAL)
            assert fixture.stall_entered.wait(TIMEOUT), (
                label, 'provider never entered the stall gate')
            assert len(fixture.requests) == 1, (label, fixture.requests)
            assert_request(fixture.requests[0], STALL_PROMPT, label)

            # Type ahead while the provider gate still holds the stream open.
            session.send(AHEAD_DRAFT)
            session.expect(AHEAD_DRAFT)
            assert not fixture.stall_closed.is_set(), (label, 'stream closed early')
            assert len(fixture.requests) == 1, (
                label, 'busy typing submitted a request', fixture.requests)
            assert not fixture.db.exists(), (label, 'busy draft touched storage')

            session.send(key)
            assert fixture.stall_closed.wait(TIMEOUT), (
                label, 'cancellation did not close the stalled stream',
                session.text[-900:])
            session.expect('Cancelled')
            # Crossing the event gate proves the client aborted the request;
            # no automatic retry may have reached the provider.
            assert len(fixture.requests) == 1, (
                label, 'cancellation retried the provider', fixture.requests)
            for suffix in ('', '-journal', '-wal', '-shm'):
                assert not Path(f'{fixture.db}{suffix}').exists(), (
                    label, 'cancelled turn created storage', suffix)

            # An ordinary idle key clears the notice without editing the
            # retained draft; the normal idle footer must return.
            session.send(b'\x1b[F')
            session.expect('fixture\n')
            assert len(fixture.requests) == 1, (
                label, 'returning to idle sent a request', fixture.requests)
            assert not fixture.db.exists(), (label, 'idle redraw touched storage')

            # Submit the preserved draft exactly once.
            session.send('\r')
            try:
                request = fixture.wait_request(1)
            except AssertionError as exc:
                raise AssertionError(
                    (label, 'preserved draft was not submitted', exc,
                     session.text[-900:])) from None
            assert_request(request, AHEAD_DRAFT, label)
            session.expect(DRAFT_REPLY)
            session.expect('fixture\n')
            assert len(fixture.requests) == 2, (
                label, 'draft submitted more than once or retried', fixture.requests)
            assert fixture.draft_answered == 1, (label, fixture.draft_answered)

            status = session.quit()
            assert status == 0, (label, status, session.text[-900:])
            assert_restored(session, before, label)
            assert len(fixture.requests) == 2, (
                label, 'requests changed during quit', fixture.requests)

            read_stored(fixture, label)
            assert len(fixture.requests) == 2, (
                label, 'session inspection contacted the provider', fixture.requests)


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    before = default_termios()
    for label, key in (('Esc', b'\x1b'), ('Ctrl-C', b'\x03')):
        run_case(binary, label, key, before)
    print('OK: cancellation preserves the typed-ahead draft and submits it once')


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1].startswith('-'):
        sys.exit(f'Usage: python3 -B {sys.argv[0]} ./term-llm')
    main()
